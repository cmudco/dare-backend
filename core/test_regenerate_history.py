from asgiref.sync import async_to_sync
from django.contrib.auth import get_user_model
from django.db import connection
from django.test import TransactionTestCase
from django.test.utils import CaptureQueriesContext

from artifacts.constants import ArtifactKind
from artifacts.services.artifact_service import (
    create_artifact_sync,
    create_artifact_version_sync,
)
from conversations.constants import MAX_TOOL_ROUNDS, SenderType, ToolCallOrigin
from conversations.models import Conversation, Message, MessageToolCall
from conversations.services.message_helpers.db_helpers import (
    fetch_preceding_user_message,
)
from core.services.llm_helpers.history_helpers import (
    SOURCE_LEFT_OUT,
    get_conversation_history,
)
from core.services.llm_helpers.tool_turn_helpers import TOOL_BUDGET_SPENT_NOTE


history_of = async_to_sync(get_conversation_history)


class RegenerateHistoryTests(TransactionTestCase):
    def setUp(self):
        user = get_user_model().objects.create_user(
            email="regen@example.test", password="test-only"
        )
        self.conversation = Conversation.active_objects.create(
            user=user, conversation_id="regen-history", title="Charts"
        )
        self.intro = self.add(SenderType.PLAYER, "Hi")
        self.add(SenderType.AI_ASSISTANT, "Hello")
        self.first_ask = self.add(SenderType.PLAYER, "Chart the first 5 years")
        self.first_reply = self.add(SenderType.AI_ASSISTANT, "Chart of 1871-1875")
        self.add(SenderType.PLAYER, "Actually the last 5 years")
        self.latest_reply = self.add(SenderType.AI_ASSISTANT, "")

    def add(self, sender, text):
        return Message.active_objects.create(
            conversation=self.conversation, sender_type=sender, message=text
        )

    def contents(self, before):
        history = async_to_sync(get_conversation_history)(
            self.conversation, before=before
        )
        return [turn["content"] for turn in history]

    def test_regenerating_an_older_reply_sees_only_what_came_before_it(self):
        prompt = async_to_sync(fetch_preceding_user_message)(
            self.conversation, self.first_reply
        )

        self.assertEqual(prompt, self.first_ask)
        self.assertEqual(self.contents(self.first_reply), ["Hi", "Hello"])

    def test_a_new_reply_sees_every_earlier_turn(self):
        self.assertEqual(
            self.contents(self.latest_reply),
            ["Hi", "Hello", "Chart the first 5 years", "Chart of 1871-1875"],
        )


class ArtifactHistoryTests(TransactionTestCase):
    def test_the_model_sees_a_source_again_but_never_a_files_bytes(self):
        user = get_user_model().objects.create_user(
            email="parks@example.test", password="test-only"
        )
        chat = Conversation.active_objects.create(user=user, title="Parks")
        reply = Message.active_objects.create(
            conversation=chat, sender_type=SenderType.AI_ASSISTANT, message="Here."
        )
        for kind, content in (
            (ArtifactKind.PAGE, "<h1>Zion</h1>"),
            (ArtifactKind.PDF, "data:application/pdf;base64,JVBERi0x"),
        ):
            create_artifact_sync(
                conversation=chat,
                message=reply,
                title=f"A {kind}",
                content=content,
                kind=kind,
                source_tool="a_tool",
            )
        for _ in range(2):  # the turn being answered
            Message.active_objects.create(
                conversation=chat, sender_type=SenderType.PLAYER, message="now"
            )

        [turn] = async_to_sync(get_conversation_history)(chat)

        self.assertIn("<h1>Zion</h1>", turn["content"])
        self.assertIn("A pdf", turn["content"])
        self.assertNotIn("base64", turn["content"])

    def make_pages(self, email, sizes):
        """A chat in which each reply made one page, its history and the queries."""
        user = get_user_model().objects.create_user(email=email)
        chat = Conversation.active_objects.create(user=user, title="Pages")
        for number, size in enumerate(sizes, start=1):
            reply = Message.active_objects.create(
                conversation=chat, sender_type=SenderType.AI_ASSISTANT, message="Here."
            )
            page = create_artifact_sync(
                conversation=chat,
                message=reply,
                title=f"Page {number}",
                content="old",
                kind=ArtifactKind.PAGE,
                source_tool="make",
            )
            create_artifact_version_sync(page, content=str(number) * size)
        with CaptureQueriesContext(connection) as queries:
            history = history_of(
                chat,
                before=chat.messages.create(
                    sender_type=SenderType.AI_ASSISTANT, message=""
                ),
            )
        return [turn["content"] for turn in history], len(queries)

    def test_sources_share_one_room_and_the_newest_come_first(self):
        turns, _ = self.make_pages(
            "room@example.test", [30_000, 5_000, 23_000, 10_000, 25_000]
        )

        shown = [turn.count(str(number)) for number, turn in enumerate(turns, start=1)]
        # 24,000 at most of one page and 60,000 of all of them, the newest first.
        self.assertGreater(shown[4], 23_999)
        self.assertGreater(shown[3], 9_999)
        self.assertGreater(shown[2], 22_999)
        for number in (1, 2):
            left_out = turns[number - 1]
            self.assertIn(f"Page {number}", left_out)
            self.assertIn(SOURCE_LEFT_OUT, left_out)
            self.assertLess(len(left_out), 400)

    def test_things_made_cost_no_query_each(self):
        _, few = self.make_pages("few@example.test", [10, 10])
        _, many = self.make_pages("many@example.test", [10] * 6)
        self.assertEqual(few, many)


class ToolBudgetHistoryTests(TransactionTestCase):
    def setUp(self):
        user = get_user_model().objects.create_user(
            email="budget@example.test", password="test-only"
        )
        self.conversation = Conversation.active_objects.create(
            user=user, conversation_id="budget-history", title="Edits"
        )

    def reply_after_tool_rounds(self, rounds):
        Message.active_objects.create(
            conversation=self.conversation,
            sender_type=SenderType.PLAYER,
            message="Make eight edits",
        )
        reply = Message.active_objects.create(
            conversation=self.conversation,
            sender_type=SenderType.AI_ASSISTANT,
            message="Four of the eight edits are done.",
        )
        for round_index in range(1, rounds + 1):
            MessageToolCall.objects.create(
                message=reply,
                tool_call_id=f"call-{round_index}",
                tool_name="change",
                server_slug="dare",
                origin=ToolCallOrigin.DARE,
                status="completed",
                round_index=round_index,
                arguments={},
                result="ok",
            )
        Message.active_objects.create(
            conversation=self.conversation,
            sender_type=SenderType.PLAYER,
            message="Carry on",
        )
        next_reply = Message.active_objects.create(
            conversation=self.conversation,
            sender_type=SenderType.AI_ASSISTANT,
            message="",
        )
        history = async_to_sync(get_conversation_history)(
            self.conversation, before=next_reply
        )
        return [turn["content"] for turn in history]

    def test_a_reply_cut_off_at_the_tool_limit_keeps_the_note_it_was_given(self):
        contents = self.reply_after_tool_rounds(MAX_TOOL_ROUNDS)

        self.assertEqual(
            contents[-2:],
            [TOOL_BUDGET_SPENT_NOTE, "Four of the eight edits are done."],
        )

    def test_a_reply_that_stopped_on_its_own_gets_no_note(self):
        contents = self.reply_after_tool_rounds(MAX_TOOL_ROUNDS - 1)

        self.assertNotIn(TOOL_BUDGET_SPENT_NOTE, contents)
