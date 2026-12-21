from unittest.mock import AsyncMock, Mock, patch

from asgiref.sync import async_to_sync
from django.test import TestCase, TransactionTestCase, override_settings

from conversations.constants import SenderType
from conversations.models import LLM, Conversation, Message
from conversations.services.message_coordinator import MessageCoordinator
from conversations.services.message_validation_service import MessageValidationService
from conversations.services.sharing_service import ConversationSharingService
from conversations.services.turn_files import (
    BotFilesUnavailable,
    hold_to_readable_files,
)
from core.services.sb_client import SocraticBooksClient
from files.models import File
from users.models import User

BOT_ID = 7
LOCAL_CACHE = {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}}


def make_user(name):
    return User.objects.create_user(email=f"{name}@example.test", password="test-only")


def make_file(user, name):
    return File.active_objects.create(user=user, name=name, file=f"files/{name}")


def turn(**picked):
    """A turn as the browser sent it, through the real socket parser."""
    return MessageValidationService.validate_and_parse({"message": "Hi", **picked})


class TurnFilesTests(TestCase):
    """A chat reads only the files its user, its fork or its bot has."""

    def setUp(self):
        self.user = make_user("reader")
        self.other = make_user("other")
        self.mine = make_file(self.user, "mine.txt")
        self.theirs = make_file(self.other, "theirs.txt")

    def _chat(self, **fields):
        return Conversation.active_objects.create(**{"user": self.user, **fields})

    def test_every_way_of_picking_a_file_drops_other_peoples(self):
        for key in ("file_ids", "embedding_ids", "media_ids"):
            with self.subTest(key=key):
                data = turn(
                    **{key: [self.mine.pk, self.theirs.pk]},
                    file_owner_id=self.other.pk,
                )

                hold_to_readable_files(data, self._chat())

                self.assertEqual(data[key], [self.mine.pk])
                self.assertIsNone(data["file_owner_id"])

    def test_a_fork_reads_the_files_it_came_with_and_no_others(self):
        attached = make_file(self.other, "attached.txt")
        unshared = make_file(self.other, "unshared.txt")
        source = self._chat(
            user=self.other, is_published=True, selected_file_ids=[self.theirs.pk]
        )
        message = Message.active_objects.create(
            conversation=source, sender_type=SenderType.PLAYER, message="Read this"
        )
        message.files.add(attached)
        fork = ConversationSharingService.fork(source.conversation_id, self.user)
        # Its new owner may edit the selection, which must not widen access.
        fork.selected_file_ids = [unshared.pk]
        fork.save()
        copy = fork.clone()

        for chat in (fork, copy):
            data = turn(
                file_ids=[self.mine.pk, self.theirs.pk, attached.pk, unshared.pk]
            )
            hold_to_readable_files(data, chat)
            self.assertEqual(
                data["file_ids"], [self.mine.pk, self.theirs.pk, attached.pk]
            )
            self.assertEqual(data["file_owner_id"], self.other.pk)


@override_settings(CACHES=LOCAL_CACHE)
class BotTurnFilesTests(TestCase):
    """The bot's file list comes from Socratic Books, not from the browser."""

    def setUp(self):
        SocraticBooksClient.invalidate_bot_billing_config(BOT_ID)
        self.teacher = make_user("teacher")
        self.student = make_user("student")
        self.book = make_file(self.teacher, "book.pdf")
        self.exam_key = make_file(self.teacher, "exam-key.pdf")
        self.stranger = make_file(make_user("stranger"), "private.pdf")
        # A teacher can type any id into a bot, so ownership still applies.
        self.bot_files = [self.book.pk, self.stranger.pk]
        self.enterContext(
            patch.object(SocraticBooksClient, "_base_url", return_value="http://sb")
        )
        self.enterContext(
            patch.object(SocraticBooksClient, "_headers", return_value={"X": "1"})
        )
        self.sb = self.enterContext(
            patch("core.services.sb_client.requests.get", side_effect=self._config)
        )

    def _config(self, *args, **kwargs):
        body = {
            "botId": BOT_ID,
            "ownerDareUserId": self.teacher.pk,
            "dareFileIds": self.bot_files,
        }
        return Mock(status_code=200, json=lambda: body)

    def _ask(self, user, *files):
        chat = Conversation.active_objects.create(user=user, bot_id=BOT_ID)
        data = turn(embedding_ids=[file.pk for file in files])
        hold_to_readable_files(data, chat)
        return data

    def test_students_and_visitors_read_only_the_bots_own_files(self):
        for user in (self.student, None):
            with self.subTest(signed_in=user is not None):
                data = self._ask(user, self.book, self.exam_key, self.stranger)

                self.assertEqual(data["embedding_ids"], [self.book.pk])
                self.assertEqual(data["file_owner_id"], self.teacher.pk)

    def test_a_file_attached_a_moment_ago_is_read(self):
        self._ask(self.student, self.book)
        self.bot_files.append(self.exam_key.pk)

        data = self._ask(self.student, self.book, self.exam_key)

        self.assertEqual(data["embedding_ids"], [self.book.pk, self.exam_key.pk])

    def test_the_turn_fails_when_the_bot_cannot_be_checked(self):
        self.sb.side_effect = None
        self.sb.return_value = Mock(status_code=500, text="down")

        with self.assertRaises(BotFilesUnavailable):
            self._ask(self.student, self.book)


@override_settings(CACHES=LOCAL_CACHE)
class ChatTurnTests(TransactionTestCase):
    """The rule holds on the real path from a sent message to the model request."""

    def test_a_sent_message_neither_reads_nor_attaches_another_users_file(self):
        user = make_user("reader")
        mine = make_file(user, "mine.txt")
        theirs = make_file(make_user("other"), "theirs.txt")
        llm = LLM.objects.create(
            name="m",
            identifier="m",
            provider="claude",
            input_token_rate_per_million=1,
            output_token_rate_per_million=1,
        )
        chat = Conversation.active_objects.create(user=user, title="Chat")
        coordinator = MessageCoordinator(
            conversation=chat, user=user, send_callback=AsyncMock()
        )
        coordinator.billing_service.check_sufficient_credits = AsyncMock(
            return_value=True
        )
        coordinator._drop_disabled_sources = AsyncMock()
        coordinator.tool_loop_service.run = AsyncMock(side_effect=RuntimeError("stop"))

        with patch(
            "conversations.services.message_coordinator.get_chat_dispatch_credentials",
            AsyncMock(),
        ):
            async_to_sync(coordinator.handle_new_message)(
                turn(file_ids=[mine.pk, theirs.pk], model_id=str(llm.pk)),
                sender_name=user.email,
            )

        request = coordinator.tool_loop_service.run.await_args.kwargs["request"]
        self.assertEqual(request.context.file_ids, [mine.pk])
        question = chat.messages.get(sender_type=SenderType.PLAYER)
        self.assertEqual(list(question.files.all()), [mine])
