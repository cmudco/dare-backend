import json
from importlib import import_module
from unittest.mock import AsyncMock, Mock, patch

from asgiref.sync import async_to_sync
from django.apps import apps
from django.test import TestCase, TransactionTestCase, override_settings
from rest_framework.test import APIClient

from conversations.constants import ErrorCode, ErrorMessage, SenderType
from conversations.models import LLM, Conversation, Message
from conversations.services.message_coordinator import MessageCoordinator
from conversations.services.message_validation_service import MessageValidationService
from conversations.services.sharing_service import ConversationSharingService
from conversations.services.turn_files import (
    BotFilesUnavailable,
    hold_to_readable_files,
)
from core.services.llm_helpers.semantic_context_helpers import (
    add_semantic_context_to_messages,
)
from core.services.sb_client import SocraticBooksClient
from dare_tools.services.retrieval_tool_executor import (
    RetrievalScope,
    RetrievalToolExecutor,
)
from files.models import File
from users.models import User

BOT_ID = 7
CONVERSATIONS_URL = "/api/conversations/"
SEMANTIC_CONTEXT = "core.services.llm_helpers.semantic_context_helpers"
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
        self.migration = import_module(
            "conversations.migrations.0121_conversation_shared_files"
        )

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

    def _message(self, chat, *files, cost=None):
        message = Message.active_objects.create(
            conversation=chat, sender_type=SenderType.PLAYER, message="", cost=cost
        )
        message.files.add(*files)
        return message

    def test_existing_forks_keep_what_they_came_with_and_lose_the_rest(self):
        added_later = make_file(self.other, "added-later.txt")
        fork = self._chat(
            file_owner_id=self.other.pk, selected_file_ids=[added_later.pk]
        )
        copied = self._message(fork, self.theirs)
        sent = self._message(fork, self.theirs, added_later, self.mine, cost=0)

        self.migration.record_files_of_existing_forks(apps, None)

        self.assertCountEqual(fork.shared_files.all(), [self.theirs])
        self.assertCountEqual(copied.files.all(), [self.theirs])
        self.assertCountEqual(sent.files.all(), [self.theirs, self.mine])

    def test_existing_copies_keep_selected_files_their_owner_published(self):
        """A selection may have been edited, so it alone does not prove sharing."""
        private = make_file(self.other, "private.txt")
        for selection in (
            "selected_file_ids",
            "selected_embedding_ids",
            "selected_media_ids",
        ):
            with self.subTest(selection=selection):
                source = self._chat(
                    user=self.other, is_published=True, **{selection: [self.theirs.pk]}
                )
                picked = [self.mine.pk, self.theirs.pk, private.pk]
                fork = self._chat(file_owner_id=self.other.pk, **{selection: picked})
                copy = self._chat(**{selection: picked})

                self.migration.record_files_of_existing_forks(apps, None)

                for chat in (fork, copy):
                    chat.refresh_from_db()
                    self.assertCountEqual(chat.shared_files.all(), [self.theirs])
                    self.assertEqual(chat.file_owner_id, self.other.pk)
                    self.assertEqual(
                        getattr(chat, selection), [self.mine.pk, self.theirs.pk]
                    )
                source.refresh_from_db()
                self.assertEqual(getattr(source, selection), [self.theirs.pk])
                Conversation.active_objects.all().delete()

    def test_an_existing_copy_of_a_fork_keeps_what_the_fork_came_with(self):
        added_later = make_file(self.other, "added-later.txt")
        fork = self._chat(file_owner_id=self.other.pk)
        self._message(fork, self.theirs)
        self._message(fork, added_later, cost=0)
        copy = self._chat()
        copied = self._message(copy, self.theirs, added_later, self.mine)

        self.migration.record_files_of_existing_forks(apps, None)

        copy.refresh_from_db()
        self.assertEqual(copy.file_owner_id, self.other.pk)
        self.assertCountEqual(copy.shared_files.all(), [self.theirs])
        self.assertCountEqual(copied.files.all(), [self.theirs, self.mine])

    def test_a_copy_whose_fork_is_gone_keeps_only_its_users_files(self):
        copy = self._chat()
        copied = self._message(copy, self.theirs, self.mine)

        self.migration.record_files_of_existing_forks(apps, None)

        copy.refresh_from_db()
        self.assertIsNone(copy.file_owner_id)
        self.assertFalse(copy.shared_files.exists())
        self.assertCountEqual(copied.files.all(), [self.mine])

    def test_existing_bot_chats_keep_the_bots_files(self):
        asked = self._message(self._chat(bot_id=BOT_ID), self.theirs, cost=0)

        self.migration.record_files_of_existing_forks(apps, None)

        self.assertCountEqual(asked.files.all(), [self.theirs])

    def test_existing_selections_keep_their_ids_and_nothing_else(self):
        for saved, kept in (
            ([1, "2", "abc", None, True, 1.5, -3, [4], {"id": 5}], [1, 2]),
            ("abc", []),
            ({"7": 7}, []),
            (8, []),
        ):
            with self.subTest(saved=saved):
                chat = self._chat(selected_file_ids=saved, selected_graph_ids=[9])

                self.migration.keep_only_ids_in_selections(apps, None)

                chat.refresh_from_db()
                self.assertEqual(chat.selected_file_ids, kept)
                self.assertEqual(chat.selected_graph_ids, [9])


class OwnerFilesApiTests(TestCase):
    """The picker offers the files of others that the open chat may read."""

    def setUp(self):
        self.reader, self.owner = make_user("reader"), make_user("owner")
        self.shared = make_file(self.owner, "shared.txt")
        self.elsewhere = make_file(self.owner, "elsewhere.txt")
        self.source = self._publish(self.shared)
        self._publish(self.elsewhere)

    def _publish(self, file):
        return Conversation.active_objects.create(
            user=self.owner, is_published=True, selected_embedding_ids=[file.pk]
        )

    def _names(self, user, chat):
        client = APIClient()
        client.force_authenticate(user)
        response = client.get(
            f"/api/files/by-owner/{self.owner.pk}/",
            {"conversation": chat.conversation_id},
        )
        if response.status_code != 200:
            return response.status_code
        return [file["name"] for file in response.json()["results"]]

    def test_a_copy_offers_only_the_files_it_came_with(self):
        fork = ConversationSharingService.fork(self.source.conversation_id, self.reader)

        self.assertEqual(self._names(self.reader, fork), ["shared.txt"])

    def test_a_published_chat_shows_the_files_it_uses(self):
        self.assertEqual(self._names(self.reader, self.source), ["shared.txt"])

    def test_a_private_chat_shows_nothing_to_others(self):
        private = Conversation.active_objects.create(
            user=self.owner, selected_embedding_ids=[self.shared.pk]
        )

        self.assertEqual(self._names(self.reader, private), 404)


class ConversationApiTests(TestCase):
    """What a browser may write on a chat."""

    def setUp(self):
        self.user = make_user("reader")
        self.client = APIClient()
        self.client.force_authenticate(self.user)
        chat = Conversation.active_objects.create(user=self.user)
        self.url = f"{CONVERSATIONS_URL}{chat.conversation_id}/"

    def test_selections_are_lists_of_ids(self):
        for name in ("File", "Embedding", "Media", "Library", "Graph"):
            with self.subTest(selection=name):
                field = f"selected{name}Ids"
                for refused in (["abc"], {"1": 1}, "abc", [None]):
                    response = self.client.patch(
                        self.url, {field: refused}, format="json"
                    )
                    self.assertEqual(response.status_code, 400)

                saved = self.client.patch(self.url, {field: [3, "4"]}, format="json")
                self.assertEqual(saved.status_code, 200)
                self.assertEqual(saved.json()[field], [3, 4])
                cleared = self.client.patch(self.url, {field: []}, format="json")
                self.assertEqual(cleared.json()[field], [])

    @override_settings(DARE_INTERNAL_KEY="internal-secret")
    def test_only_socratic_books_links_a_chat_to_a_bot(self):
        body = {"botId": BOT_ID, "accessCode": "GEOLOGY-101"}
        for client in (self.client, APIClient()):
            with self.subTest(signed_in=client is self.client):
                refused = client.post(CONVERSATIONS_URL, body, format="json")
                self.assertEqual(refused.status_code, 403)

                created = client.post(
                    CONVERSATIONS_URL,
                    body,
                    format="json",
                    HTTP_X_INTERNAL_KEY="internal-secret",
                )
                self.assertEqual(created.status_code, 201)
                self.assertEqual(created.json()["botId"], BOT_ID)

        moved = self.client.patch(self.url, {"botId": BOT_ID}, format="json")
        self.assertEqual(moved.status_code, 403)
        renamed = self.client.patch(self.url, {"title": "Volcanoes"}, format="json")
        self.assertEqual(renamed.status_code, 200)


class ExportFilesTests(TestCase):
    """A PDF export shows the files its chat may use, and no others."""

    def test_a_fork_exports_shared_files_only(self):
        owner, reader = make_user("owner"), make_user("reader")
        shared, unshared, mine = (
            make_file(owner, "map.png"),
            make_file(owner, "passport.png"),
            make_file(reader, "mine.png"),
        )
        fork = Conversation.active_objects.create(user=reader, file_owner_id=owner.pk)
        fork.shared_files.add(shared)
        message = Message.active_objects.create(
            conversation=fork, sender_type=SenderType.PLAYER, message="Look"
        )
        message.files.add(shared, unshared, mine)
        client = APIClient()
        client.force_authenticate(reader)

        with patch(
            "conversations.api.views.image_data_urls", return_value=[]
        ) as inlined:
            response = client.get(
                f"/api/conversations/{fork.conversation_id}/export-pdf/"
            )

        self.assertEqual(response.status_code, 200)
        self.assertCountEqual(inlined.call_args.args[0], [shared, mine])


@override_settings(CACHES=LOCAL_CACHE)
class BotTurnFilesTests(TestCase):
    """The bot's file list comes from Socratic Bots, not from the browser."""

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

    def setUp(self):
        self.user = make_user("reader")
        self.mine = make_file(self.user, "mine.txt")

    def _send(self, chat, *files):
        """Send a message with ``files`` picked, up to the call to the model."""
        llm = LLM.objects.create(
            name="m",
            identifier="m",
            provider="claude",
            input_token_rate_per_million=1,
            output_token_rate_per_million=1,
        )
        coordinator = MessageCoordinator(
            conversation=chat, user=self.user, send_callback=AsyncMock()
        )
        coordinator.billing_service.check_sufficient_credits = AsyncMock(
            return_value=True
        )
        coordinator._drop_disabled_features = AsyncMock()
        coordinator.tool_loop_service.run = AsyncMock(side_effect=RuntimeError("stop"))

        with patch(
            "conversations.services.message_coordinator.get_chat_dispatch_credentials",
            AsyncMock(),
        ):
            async_to_sync(coordinator.handle_new_message)(
                turn(file_ids=[file.pk for file in files], model_id=str(llm.pk)),
                sender_name=self.user.email,
            )
        return coordinator

    def test_a_sent_message_neither_reads_nor_attaches_another_users_file(self):
        theirs = make_file(make_user("other"), "theirs.txt")
        chat = Conversation.active_objects.create(user=self.user, title="Chat")

        coordinator = self._send(chat, self.mine, theirs)

        request = coordinator.tool_loop_service.run.await_args.kwargs["request"]
        self.assertEqual(request.context.file_ids, [self.mine.pk])
        question = chat.messages.get(sender_type=SenderType.PLAYER)
        self.assertEqual(list(question.files.all()), [self.mine])

    def test_the_student_is_told_when_a_bots_files_cannot_be_loaded(self):
        chat = Conversation.active_objects.create(
            user=self.user, title="Chat", bot_id=BOT_ID
        )

        with patch.object(
            SocraticBooksClient, "get_bot_billing_config", return_value=None
        ):
            coordinator = self._send(chat, self.mine)

        coordinator.tool_loop_service.run.assert_not_awaited()
        reply = chat.messages.get(sender_type=SenderType.AI_ASSISTANT)
        self.assertEqual(reply.message, ErrorMessage.BOT_FILES_UNAVAILABLE)
        error = json.loads(coordinator.send_callback.await_args.args[0])
        self.assertEqual(error["errorCode"], ErrorCode.STREAM_ERROR)
        self.assertEqual(error["errorMessage"], ErrorMessage.BOT_FILES_UNAVAILABLE)


class SearchedFilesTests(TransactionTestCase):
    def test_each_file_is_searched_in_its_owners_index(self):
        reader, sharer, stranger = map(make_user, ("reader", "sharer", "stranger"))
        own, shared, foreign = (
            make_file(user, "a.pdf") for user in (reader, sharer, stranger)
        )
        picked = [own.pk, shared.pk, foreign.pk]
        expected = {(reader.pk, (own.pk,)), (sharer.pk, (shared.pk,))}

        def agentic():
            scope = RetrievalScope(
                embedding_ids=tuple(picked), user_id=reader.pk, file_owner_id=sharer.pk
            )
            return RetrievalToolExecutor().execute({"query": "rent"}, None, scope)

        def advanced():
            return add_semantic_context_to_messages(
                document_processor=Mock(),
                messages=[],
                query="rent",
                embedding_ids=picked,
                tag_ids=None,
                folder_ids=None,
                library_ids=None,
                user_id=reader.pk,
                payer_bot_id=None,
                file_owner_id=sharer.pk,
                is_socratic_mode=False,
                similarity_threshold=0.5,
                max_context_snippets=4,
            )

        for search in (agentic, advanced):
            with (
                self.subTest(mode=search.__name__),
                patch(f"{SEMANTIC_CONTEXT}.build_pipeline") as build_pipeline,
            ):
                run = build_pipeline.return_value.run
                run.return_value = Mock(blocks=[], trace=None)
                async_to_sync(search)()
                requests = [call.args[0] for call in run.call_args_list]
                self.assertEqual(
                    {(request.user_id, request.file_ids) for request in requests},
                    expected,
                )
