"""A recording is paid for by its length, and only real recordings are read."""

import asyncio
import os
import struct
import subprocess
import tempfile
from decimal import Decimal
from shutil import which
from unittest import skipUnless
from unittest.mock import AsyncMock, Mock, patch

from asgiref.sync import async_to_sync
from django.test import SimpleTestCase, TransactionTestCase

from billing.exceptions import PaymentRequiredError
from billing.models import CreditHold, Transaction, Wallet
from conversations.namespaces.chat import ChatNamespace
from core.helpers.speech_audio import UnreadableRecording, speech_parts
from core.services.whisper_service import WhisperService
from users.models import User

# The header of Matroska's 8-byte Duration element.
DURATION_TAG = b"\x44\x89\x88"
PLAYLISTS = {
    "HLS": "#EXTM3U\n#EXT-X-TARGETDURATION:9\n#EXTINF:6,\n{other}\n#EXT-X-ENDLIST\n",
    "concat": "ffconcat version 1.0\nfile {other}\n",
}


def record(path, seconds=6):
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            f"sine=duration={seconds}",
            path,
        ],
        check=True,
    )


@skipUnless(which("ffmpeg"), "ffmpeg is not installed")
class RecordingTestCase(SimpleTestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = folder.name

    def path(self, name):
        return os.path.join(self.folder, name)


class ReadingTests(RecordingTestCase):
    def read(self, name, max_seconds=60):
        return speech_parts(self.path(name), self.folder, max_seconds)

    def test_recordings_are_read_whatever_their_type(self):
        for name in ("talk.mp3", "talk.wav", "talk.m4a", "talk.webm", "talk.ogg"):
            with self.subTest(name=name):
                record(self.path(name))
                [speech] = self.read(name)
                self.assertAlmostEqual(speech.seconds, 6, delta=0.2)

    def test_a_long_recording_is_split_whole(self):
        record(self.path("lecture.m4a"), seconds=25)

        parts = self.read("lecture.m4a", max_seconds=10)

        self.assertEqual(len(parts), 3)
        self.assertAlmostEqual(sum(part.seconds for part in parts), 25, delta=0.5)

    def test_a_recording_just_over_the_limit_leaves_no_scrap(self):
        """Pieces under 0.1 seconds are refused, and the whole transcript with them."""
        record(self.path("lecture.m4a"), seconds=20)

        parts = self.read("lecture.m4a", max_seconds=10)

        self.assertEqual(len(parts), 3)
        for part in parts:
            [read_back] = self.read(part.path)
            self.assertAlmostEqual(read_back.seconds, part.seconds, delta=0.1)

    def test_a_title_in_another_encoding_is_no_obstacle(self):
        record(self.path("talk.wav"))
        with open(self.path("talk.wav"), "rb") as talk:
            content = talk.read()
        title = b"LIST\x10\x00\x00\x00INFOINAM\x04\x00\x00\x00\xe9t\xe9\x00"
        size = struct.pack("<I", len(content) + len(title) - 8)
        with open(self.path("titled.wav"), "wb") as talk:
            talk.write(content[:4] + size + content[8:] + title)

        self.assertEqual(len(self.read("titled.wav")), 1)

    def test_a_playlist_cannot_pull_in_another_file(self):
        record(self.path("other.mp3"))
        for kind, playlist in PLAYLISTS.items():
            for name in ("upload.mp3", "upload.m3u8"):
                with self.subTest(kind=kind, name=name):
                    with open(self.path(name), "w") as upload:
                        upload.write(playlist.format(other="other.mp3"))
                    with self.assertRaises(UnreadableRecording):
                        self.read(name)


class TranscriptionChargeTests(RecordingTestCase, TransactionTestCase):
    def setUp(self):
        super().setUp()
        self.user = User.objects.create_user(email="ranger@example.com", password="x")
        record(self.path("talk.webm"), seconds=60)
        with open(self.path("talk.webm"), "rb") as talk:
            self.talk = talk.read()
        self.service = WhisperService("sk-dare", self.user)
        self.provider = AsyncMock(return_value="Half Dome")
        self.service.client = Mock()
        self.service.client.audio.transcriptions.create = self.provider

    def set_balance(self, amount):
        Wallet.objects.filter(user=self.user).update(balance=Decimal(amount))

    def transcribe(self):
        return async_to_sync(self.service.transcribe_bytes)(self.talk)

    def test_a_minute_costs_its_price(self):
        self.set_balance("1")

        self.assertEqual(self.transcribe(), "Half Dome")

        charge = Transaction.objects.get(user=self.user)
        self.assertAlmostEqual(charge.amount, Decimal("0.006"), places=4)
        self.assertEqual(Wallet.objects.get(user=self.user).balance, 1 - charge.amount)
        self.assertFalse(CreditHold.objects.exists())

    def test_a_forged_length_changes_nothing(self):
        """WebM keeps its length in one float that an uploader can overwrite."""
        self.set_balance("1")
        record(self.path("file.mkv"), seconds=60)
        with open(self.path("file.mkv"), "rb") as recording:
            content = recording.read()
        at = content.index(DURATION_TAG) + len(DURATION_TAG)
        for forged in (0.0, -60_000_000.0):
            with self.subTest(forged=forged):
                with open(self.path("forged.webm"), "wb") as upload:
                    upload.write(
                        content[:at] + struct.pack(">d", forged) + content[at + 8 :]
                    )
                before = Wallet.objects.get(user=self.user).balance

                async_to_sync(self.service.transcribe)(self.path("forged.webm"))

                after = Wallet.objects.get(user=self.user).balance
                self.assertAlmostEqual(before - after, Decimal("0.006"), places=4)

    def test_nothing_is_sent_without_credit_for_it(self):
        self.set_balance("0.001")

        with self.assertRaises(PaymentRequiredError):
            self.transcribe()
        self.provider.assert_not_awaited()

    def test_pieces_are_sent_together_and_read_in_order(self):
        self.set_balance("1")
        running, most = 0, 0

        async def answer(file, **_):
            nonlocal running, most
            running += 1
            most = max(most, running)
            piece = most
            # The first piece takes longest.
            await asyncio.sleep(0.4 / piece)
            running -= 1
            return f"piece {piece}"

        self.provider.side_effect = answer

        async def read():
            return [
                text
                async for text in self.service.transcribe_parts(
                    self.path("talk.webm"), max_seconds=25
                )
            ]

        self.assertEqual(async_to_sync(read)(), ["piece 1", "piece 2", "piece 3"])
        self.assertEqual(most, 3)
        charged = Transaction.objects.filter(user=self.user)
        self.assertEqual(charged.count(), 3)
        self.assertAlmostEqual(
            sum(charge.amount for charge in charged), Decimal("0.006"), places=4
        )

    def test_only_text_that_arrived_is_charged(self):
        """The first piece fails after the others are done."""
        self.set_balance("1")
        sent = 0

        async def answer(file, **_):
            nonlocal sent
            sent += 1
            if sent > 1:
                return "Half Dome"
            await asyncio.sleep(0.2)
            raise RuntimeError("provider down")

        self.provider.side_effect = answer

        async def read():
            async for _ in self.service.transcribe_parts(
                self.path("talk.webm"), max_seconds=25
            ):
                pass

        with self.assertRaises(RuntimeError):
            async_to_sync(read)()
        self.assertEqual(sent, 3)
        self.assertEqual(Wallet.objects.get(user=self.user).balance, 1)
        self.assertFalse(CreditHold.objects.exists())

    def test_a_failed_transcription_is_free(self):
        self.set_balance("1")
        self.provider.side_effect = RuntimeError("provider down")

        with self.assertRaises(RuntimeError):
            self.transcribe()
        self.assertEqual(Wallet.objects.get(user=self.user).balance, 1)
        self.assertFalse(CreditHold.objects.exists())


class VisitorVoiceTests(SimpleTestCase):
    def test_a_signed_out_visitor_cannot_use_voice_input(self):
        namespace = ChatNamespace()
        namespace.sessions["sid"] = {"user": None, "subscriptions": {"PARK1"}}
        namespace.coordinators["sid_PARK1"] = Mock(user=None)

        with patch.object(WhisperService, "for_platform") as whisper:
            answer = async_to_sync(namespace.on_send_voice_message)(
                "sid", {"conversationId": "PARK1", "audio": "AAAA"}
            )

        self.assertIn("Sign in", answer["error"])
        whisper.assert_not_called()
