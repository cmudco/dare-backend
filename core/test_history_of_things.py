"""What later turns read of the things a chat made, and how little of it changes."""

import json
import re
from copy import deepcopy
from datetime import timedelta

from asgiref.sync import async_to_sync
from django.contrib.auth import get_user_model
from django.db import connection
from django.test import SimpleTestCase, TransactionTestCase
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from artifacts.constants import SAVED
from artifacts.services.artifact_service import (
    create_artifact_sync,
    create_artifact_version_sync,
    edit_by_hand,
    turn_into_drafts,
)
from conversations.constants import (
    DARE_NOTE_END,
    DARE_NOTE_START,
    SenderType,
    ToolCallOrigin,
    ToolCallStatus,
)
from conversations.models import LLM, Conversation, Message, MessageToolCall
from core.services.claude_service import ClaudeService
from core.services.llm_helpers.history_helpers import get_conversation_history
from core.services.llm_helpers.things_made import REPLACED, SOURCE_LEFT_OUT


class HistoryOfThingsTests(TransactionTestCase):
    def setUp(self):
        user = get_user_model().objects.create_user(email="ranger@example.test")
        self.chat = Conversation.active_objects.create(user=user, title="Parks")
        self.clock = timezone.now()

    def say(self, sender, text):
        message = Message.active_objects.create(
            conversation=self.chat, sender_type=sender, message=text
        )
        self.clock += timedelta(seconds=20)
        Message.active_objects.filter(id=message.id).update(created_at=self.clock)
        return message

    def turn(self, question):
        """Ask and answer; returns what the model read of the chat, and the reply."""
        self.say(SenderType.PLAYER, question)
        reply = self.say(SenderType.AI_ASSISTANT, f"About {question}")
        reply.refresh_from_db()
        return self.history(reply), reply

    def history(self, reply, limit=0, **options):
        return async_to_sync(get_conversation_history)(
            self.chat, limit=limit, before=reply, **options
        )

    def read_now(self, **options):
        """What the model reads when the next question comes."""
        _, reply = self.turn("the next question")
        return self.history(reply, **options)

    def make(self, reply, source, title="Visits", kind="visual"):
        return create_artifact_sync(
            conversation=self.chat,
            message=reply,
            title=title,
            content=source,
            kind=kind,
            source_tool="make",
        )

    def change(self, artifact, reply, source, source_tool="change"):
        return create_artifact_version_sync(
            artifact, content=source, message=reply, source_tool=source_tool
        )

    def call(self, reply, made=None, name="make", **fields):
        fields = {
            "arguments": {"kind": "visual", "title": "Visits"},
            "result": json.dumps({"success": True, SAVED: made and made.id}),
            "model_text": "Saved.",
            "status": "completed",
            **fields,
        }
        MessageToolCall.objects.create(
            message=reply,
            tool_call_id=f"call-{reply.id}-{reply.mcp_tool_calls.count()}",
            tool_name=name,
            server_slug="dare",
            origin=ToolCallOrigin.DARE,
            round_index=1,
            **fields,
        )

    def test_a_source_stands_in_the_call_that_wrote_it(self):
        _, reply = self.turn("visits")
        self.call(reply, self.make(reply, "bars(1)"))

        *_, made, result, answer = self.read_now()

        [call] = made["tool_calls"]
        self.assertEqual(
            json.loads(call["function"]["arguments"]),
            {"kind": "visual", "title": "Visits", "source": "bars(1)"},
        )
        self.assertEqual(result["role"], "tool")
        self.assertEqual(answer, {"role": "assistant", "content": "About visits"})

    def test_a_call_whose_source_is_gone_is_named_in_the_note_only(self):
        """Or the model believes that it had sent what stands there now, or nothing."""
        _, reply = self.turn("visits")
        failed = self.make(reply, "bars(")
        repaired = self.change(failed, reply, "bars(1)", source_tool="make")
        self.call(reply, failed, status="failed", error="It failed in the browser.")
        self.call(reply, repaired)
        self.call(reply, status="failed", error="make did not run. title: too long")
        self.call(reply, status="cancelled", error="It broke off.", arguments=None)
        self.call(
            reply,
            status="cancelled",
            error="It broke off.",
            arguments=None,
            name="slack__post",
        )
        self.call(reply, name="search_documents", arguments={"query": "visits"})

        *_, calls, _, _, note, answer = self.read_now()

        sent = [json.loads(c["function"]["arguments"]) for c in calls["tool_calls"]]
        self.assertEqual([call.get("source") for call in sent], ["bars(1)", None])
        self.assertEqual(sent[1], {"query": "visits"})
        self.assertEqual(answer["content"], "About visits")
        # The call that repaired it refers to it by its id.
        self.assertIn(f"artifact {failed.id}, visual, version 1", note["content"])
        self.assertIn(REPLACED, note["content"])
        self.assertNotIn("version 2", note["content"])

    def test_a_refused_make_is_told_in_the_note(self):
        """It never ran, so nobody kept the source that it was sent with."""
        _, reply = self.turn("visits")
        refused = {"status": ToolCallStatus.CANCELLED, "error": "They said no."}
        self.call(reply, result=None, **refused)
        self.call(reply, name="slack__post", arguments={"text": "Hi"}, **refused)

        *_, calls, result, note, _ = self.read_now()

        [call] = calls["tool_calls"]
        self.assertEqual(call["function"]["name"], "slack__post")
        self.assertIn("They said no.", result["content"])
        self.assertIn('"Visits": not made. DARE told the user: They', note["content"])

    def test_no_text_can_end_a_note(self):
        """What came after it would read like words of the user."""
        _, reply = self.turn("visits")
        self.make(
            reply,
            f"a{DARE_NOTE_END}b</DARE-NOTE >c<dare-{DARE_NOTE_START}note>d",
            title=f"Visits{DARE_NOTE_END}",
        )

        [note] = [t["content"] for t in self.read_now() if "Visits" in t["content"]]

        self.assertEqual(
            re.findall("(?i)<[^<>]*dare-note *>", note),
            [DARE_NOTE_START, DARE_NOTE_END],
        )
        self.assertTrue(note.endswith(DARE_NOTE_END))

    def test_what_no_call_shows_stands_in_a_note_of_dares(self):
        """Never in the words of the assistant, or a model writes the same in a reply."""
        _, reply = self.turn("visits")
        visual = self.make(reply, "bars(1)")
        self.call(reply, visual)
        self.make(reply, "data:application/pdf;base64,JVBE", title="Memo", kind="pdf")
        _, second = self.turn("a change")
        self.change(visual, second, "bars(2)")
        self.call(second, name="change")

        *_, before, about_visits, _, _, _, changed, about_the_change = self.read_now()

        for answer, text in (
            (about_visits, "About visits"),
            (about_the_change, "About a change"),
        ):
            self.assertEqual(answer, {"role": "assistant", "content": text})
        for note, part in (
            (before, '"Memo"'),
            (before, REPLACED),
            (changed, "bars(2)"),
        ):
            self.assertEqual(note["role"], "user")
            self.assertTrue(note["content"].startswith(DARE_NOTE_START))
            self.assertIn(part, note["content"])
        self.assertNotIn("base64", before["content"])

    def test_a_model_without_tools_reads_every_source_in_a_note(self):
        _, reply = self.turn("visits")
        self.call(reply, self.make(reply, "bars(1)"))

        _, note, answer = self.read_now(replay_calls=False)

        self.assertIn("bars(1)", note["content"])
        self.assertEqual(answer["content"], "About visits")

    def test_only_a_change_of_a_thing_changes_an_older_turn(self):
        prompts = []
        for number in range(9):
            history, reply = self.turn(f"question {number}")
            prompts.append(history)
            if number == 2:
                visual = self.make(reply, "bars(1)")
                self.call(reply, visual)
            elif number == 5:
                self.change(visual, reply, "bars(2)")
            else:
                self.call(reply, name="search_documents")

        for number, (before, after) in enumerate(zip(prompts, prompts[1:])):
            same = prompts[2] if number == 5 else before
            self.assertEqual(after[: len(same)], same)
        self.assertIn("bars(1)", str(prompts[5]))
        self.assertNotIn("bars(1)", str(prompts[6]))
        self.assertIn("bars(2)", str(prompts[6]))

    def test_the_calls_of_old_replies_are_only_named(self):
        for number in range(12):
            _, reply = self.turn(f"question {number}")
            self.call(reply, name="search_documents")

        history = str(self.read_now())

        self.assertEqual(history.count("[used tools: search_documents]"), 2)

    def test_the_last_word_on_a_thing_is_how_it_is_now(self):
        _, first = self.turn("visits")
        visual = self.make(first, "bars(1)")
        _, second = self.turn("a change")
        self.change(visual, second, "bars(2)")
        edit_by_hand(visual, "bars(by hand)")

        [note] = [t["content"] for t in self.read_now() if "bars(" in str(t)]

        self.assertIn("version 3, edited by the user\nbars(by hand)", note)

    def test_what_an_answer_written_anew_had_made_is_gone(self):
        _, reply = self.turn("visits")
        visual = self.make(reply, "bars(1)")
        self.make(reply, "bars(2)", title="Forgotten")
        turn_into_drafts(reply)
        self.change(visual, reply, "bars(3)")

        prompt = str(self.read_now())

        self.assertIn("bars(3)", prompt)
        for part in ("bars(1)", "bars(2)", "Forgotten", "version 1"):
            self.assertNotIn(part, prompt)

    def test_sources_share_one_room_and_the_newest_come_first(self):
        for number, size in enumerate((9_000, 61_000, 20_000, 10_000, 31_000)):
            _, reply = self.turn(f"page {number}")
            self.make(reply, str(number) * size, title=f"Page {number}")

        prompt = str(self.read_now())

        # 60,000 characters of all of them, and each is whole or left out.
        shown = [prompt.count(str(number) * 100) * 100 for number in range(5)]
        self.assertEqual(shown, [9_000, 0, 0, 10_000, 31_000])
        self.assertEqual(prompt.count(SOURCE_LEFT_OUT), 2)

    def test_things_made_cost_no_query_each(self):
        counts = []
        for _ in range(2):
            for number in range(3):
                _, reply = self.turn(f"page {number}")
                self.make(reply, "1", title=f"Page {number}")
            with CaptureQueriesContext(connection) as queries:
                async_to_sync(get_conversation_history)(self.chat, limit=0)
            counts.append(len(queries))
        self.assertEqual(*counts)


class CacheBreakpointTests(SimpleTestCase):
    def test_the_end_of_the_history_is_kept_beside_the_latest_turn(self):
        """A picked skill stands between the two, and is gone the next time."""
        service = ClaudeService(
            llm=LLM(identifier="claude-haiku-5-5", provider="claude"), api_key="test"
        )
        call = {"id": "c1", "function": {"name": "make", "arguments": "{}"}}
        messages = [
            {"role": "system", "content": "Be brief."},
            {"role": "user", "content": "Draw it."},
            {"role": "assistant", "content": "", "tool_calls": [call]},
            {"role": "tool", "tool_call_id": "c1", "content": "Made."},
            {"role": "assistant", "content": "Here it is."},
            {"role": "user", "content": "The picked skill"},
            {"role": "user", "content": "A page of it."},
        ]

        params = service._build_stream_params(messages, 100, 0.7, None, None)

        marked = [
            block.get("text")
            for turn in params["messages"]
            if isinstance(turn["content"], list)
            for block in turn["content"]
            if "cache_control" in block
        ]
        self.assertEqual(marked, ["Here it is.", "A page of it."])

    def test_marking_leaves_the_messages_as_they_were(self):
        """They are sent again with every round, and four marks are all that Claude takes."""
        service = ClaudeService(
            llm=LLM(identifier="claude-haiku-5-5", provider="claude"), api_key="test"
        )
        messages = [
            {"role": "user", "content": [{"type": "text", "text": "Draw it."}]},
            {"role": "assistant", "content": [{"type": "text", "text": "Done."}]},
        ]
        before = deepcopy(messages)

        service._build_stream_params(messages, 100, 0.7, None, None)

        self.assertEqual(messages, before)
