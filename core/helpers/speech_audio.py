"""Reads uploaded recordings with ffmpeg."""

import logging
import math
import os
import subprocess
from dataclasses import dataclass

from django.utils.translation import gettext as _

logger = logging.getLogger(__name__)

# Real audio and video only. ffmpeg goes by a file's content and not by its name, and
# playlist formats (HLS, concat) would make it open other files on this server.
RECORDING_FORMATS = (
    "aac,aiff,amr,asf,avi,caf,flac,matroska,mov,mp3,mpeg,mpegts,ogg,wav,webm"
)
ONLY_RECORDINGS = (
    "-format_whitelist",
    RECORDING_FORMATS,
    "-protocol_whitelist",
    "file",
)


class UnreadableRecording(ValueError):
    """The file is not a recording ffmpeg can read."""

    def __init__(self) -> None:
        super().__init__(_("This recording could not be read."))


def _run(command: list[str]) -> str:
    try:
        return subprocess.run(
            command, capture_output=True, text=True, errors="replace", check=True
        ).stdout.strip()
    except subprocess.CalledProcessError as error:
        logger.warning("%s refused a recording: %s", command[0], error.stderr[-500:])
        raise UnreadableRecording() from None


def _seconds(speech: str) -> float:
    """How long our own MP3 plays."""
    return float(
        _run(
            [
                "ffprobe",
                *("-v", "error", *ONLY_RECORDINGS),
                *("-show_entries", "format=duration"),
                *("-of", "default=noprint_wrappers=1:nokey=1", speech),
            ]
        )
    )


def _write_mp3(recording: str, target: str) -> None:
    """Without a bit reservoir every frame stands alone, so the MP3 can be cut anywhere."""
    _run(
        [
            "ffmpeg",
            *(*ONLY_RECORDINGS, "-i", recording, "-vn"),
            *("-acodec", "libmp3lame", "-reservoir", "0", "-compression_level", "7"),
            *("-ar", "16000", "-ac", "1", "-b:a", "64k", "-y", target),
        ]
    )


def _cut(speech: str, folder: str, seconds: float, count: int) -> list[str]:
    """Copies of ``count`` pieces of our own MP3, each ``seconds`` long."""
    cuts = ",".join(f"{seconds * index:.3f}" for index in range(1, count))
    _run(
        [
            "ffmpeg",
            *(*ONLY_RECORDINGS, "-i", speech, "-c", "copy"),
            *("-f", "segment", "-segment_times", cuts, "-reset_timestamps", "1"),
            # An MP3 header would tell a player to skip the edges of each piece.
            *("-segment_format_options", "write_xing=0"),
            *("-y", os.path.join(folder, "speech_%d.mp3")),
        ]
    )
    return [os.path.join(folder, f"speech_{index}.mp3") for index in range(count)]


@dataclass(frozen=True)
class SpeechPart:
    """One piece of a recording's sound, as a small mono MP3 of our own."""

    path: str
    seconds: float


def speech_parts(recording: str, folder: str, max_seconds: int) -> list[SpeechPart]:
    """The sound of an uploaded recording in ``folder``, in equal pieces.

    None is longer than ``max_seconds``, and none is a leftover too short to
    transcribe. The length is measured on our own MP3: the one an upload states can
    be forged.
    """
    speech = os.path.join(folder, "speech.mp3")
    _write_mp3(recording, speech)
    whole = _seconds(speech)
    count = math.ceil(whole / max_seconds)
    if count <= 1:
        return [SpeechPart(speech, whole)]
    seconds = whole / count
    return [SpeechPart(path, seconds) for path in _cut(speech, folder, seconds, count)]
