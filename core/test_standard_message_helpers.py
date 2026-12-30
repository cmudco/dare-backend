from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from asgiref.sync import async_to_sync
from django.contrib.auth import get_user_model
from django.test import SimpleTestCase, TestCase, TransactionTestCase

from artifacts.constants import ARTIFACT_TOOL_NAMES
from conversations.constants import DARE_NOTE_START, SenderType
from conversations.models import (
    LLM,
    Conversation,
    ConversationSummary,
    Message,
    MessageToolCall,
)
from core.services.dtos import ContextConfig, GenerationConfig, LLMQueryRequest
from core.services.llm_helpers import history_helpers
from core.services.llm_helpers.db_helpers import (
    get_audio_or_video_files,
    get_full_file_contents,
    get_referenced_conversations_context,
    get_referenced_summaries_context,
)
from core.services.llm_helpers.history_helpers import files_read_turn, found_for_turn
from core.services.llm_helpers.standard_message_helpers import (
    _recent_turns,
    append_document_access_status,
    append_saved_system_prompt,
    build_standard_messages,
)
from files.models import File
from skills.services.library import get_skill, skills_note


class SavedSystemPromptTests(SimpleTestCase):
    def test_saved_prompt_is_the_system_message_verbatim(self):
        messages = []

        count = append_saved_system_prompt(messages, "  Be rigorous and concise.  ")

        self.assertEqual(
            messages,
            [{"role": "system", "content": "Be rigorous and concise."}],
        )
        self.assertEqual(count, len("Be rigorous and concise."))

    def test_no_saved_prompt_does_not_manufacture_a_system_message(self):
        for prompt in (None, "", "   "):
            messages = []
            self.assertEqual(append_saved_system_prompt(messages, prompt), 0)
            self.assertEqual(messages, [])


class DocumentAccessStatusTests(SimpleTestCase):
    def test_lists_all_selected_files_and_explains_snippet_subset(self):
        messages = []

        append_document_access_status(
            messages,
            sandbox_file_names=[],
            embedding_file_names=["alpha.pdf", "beta.pdf", "gamma.pdf"],
            has_grouped_sources=False,
            has_library_sources=False,
        )

        content = messages[0]["content"]
        self.assertIn("alpha.pdf", content)
        self.assertIn("beta.pdf", content)
        self.assertIn("gamma.pdf", content)
        self.assertIn("query-matched subset", content)

    def test_no_sources_adds_no_hidden_message(self):
        messages = []

        append_document_access_status(
            messages,
            sandbox_file_names=[],
            embedding_file_names=[],
            has_grouped_sources=False,
            has_library_sources=False,
        )

        self.assertEqual(messages, [])


@patch(
    "core.services.llm_helpers.standard_message_helpers.get_selected_file_names",
    new_callable=AsyncMock,
    return_value=[],
)
@patch(
    "core.services.llm_helpers.standard_message_helpers.add_semantic_context_to_messages",
    new_callable=AsyncMock,
    return_value=[],
)
@patch(
    "core.services.llm_helpers.standard_message_helpers.get_prompt",
    new_callable=AsyncMock,
    return_value="Be brief.",
)
class FreshChatMessageTests(SimpleTestCase):
    async def test_plain_memory_off_chat_sends_only_the_user_message(self, *_):
        request = LLMQueryRequest(
            message="Hello",
            user=SimpleNamespace(id=1),
            context=ContextConfig(use_memory=False),
        )

        result = await build_standard_messages(request, None, None)

        self.assertEqual(
            result.messages,
            [
                {"role": "system", "content": "Be brief."},
                {"role": "user", "content": "Hello"},
            ],
        )

    async def test_a_chat_that_makes_things_knows_the_skills_and_the_picked_one(
        self, *_
    ):
        request = LLMQueryRequest(
            message="How visits changed",
            user=SimpleNamespace(id=1),
            generation=GenerationConfig(skill="slides"),
            dare_tool_slugs=tuple(ARTIFACT_TOOL_NAMES),
        )

        result = await build_standard_messages(request, None, None)

        system, skill, question = result.messages
        self.assertEqual(system["content"], f"Be brief.\n\n{skills_note()}")
        self.assertIn(get_skill("slides").text, skill["content"])
        self.assertEqual(question["content"], "How visits changed")
        stages = {stage["kind"]: stage for stage in result.context_trace["stages"]}
        self.assertEqual(stages["skills"]["chars"], len(skills_note()))
        self.assertEqual(stages["skill"]["name"], "slides")


class RecentTurnsTests(SimpleTestCase):
    def test_a_note_of_dares_is_not_part_of_the_talk(self):
        asked = {"role": "user", "content": "How tall is it now?"}
        note = {"role": "user", "content": f"{DARE_NOTE_START}\nbars(1)"}

        turns = [asked, note, files_read_turn(["a.pdf"]), found_for_turn(["b.pdf"])]

        self.assertEqual(_recent_turns(turns), ["user: How tall is it now?"])

    def test_a_long_reply_keeps_the_question_it_ends_with(self):
        said = "Well. " * 400 + "Tactile or visual?"
        sources = f"{history_helpers.WEB_SOURCES_HISTORY_NOTE}\n- https://a.example"
        reply = {"role": "assistant", "content": f"{said}\n\n{sources}"}

        (turn,) = _recent_turns([reply])

        self.assertTrue(turn.endswith("Tactile or visual?"))


HELENS = {
    "id": 1,
    "name": "mt-st-helens.docx",
    "content": "File: mt-st-helens.docx\n\nThe 1980 eruption killed 57 people.",
}


@patch(
    "core.services.llm_helpers.standard_message_helpers.get_full_file_contents",
    new_callable=AsyncMock,
    return_value=[HELENS],
)
@patch(
    "core.services.llm_helpers.standard_message_helpers.get_selected_file_names",
    new_callable=AsyncMock,
    return_value=[],
)
@patch(
    "core.services.llm_helpers.standard_message_helpers.get_prompt",
    new_callable=AsyncMock,
    return_value=None,
)
class FileTurnHistoryTests(TransactionTestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(
            email="file-turns@example.test", password="test-only"
        )
        self.conversation = Conversation.active_objects.create(
            user=self.user, conversation_id="file-turns", title="Volcanoes"
        )

    def ask(self, text, file_ids, llm=None):
        """Build one turn's prompt, then store the reply as the chat flow does."""
        Message.active_objects.create(
            conversation=self.conversation,
            sender_type=SenderType.PLAYER,
            message=text,
        )
        reply = Message.active_objects.create(
            conversation=self.conversation,
            sender_type=SenderType.AI_ASSISTANT,
            message="",
        )
        request = LLMQueryRequest(
            message=text,
            user=self.user,
            conversation=self.conversation,
            llm=llm,
            message_obj=reply,
            context=ContextConfig(file_ids=file_ids),
        )
        result = async_to_sync(build_standard_messages)(request, None, None)
        reply.message = f"Answer to {text}"
        reply.context_trace = result.context_trace
        reply.save()
        return result.messages

    def test_each_turn_prompt_is_a_prefix_of_the_next(self, *_):
        first = self.ask("Summarise the eruption", [HELENS["id"]])
        second = self.ask("How many died?", [HELENS["id"]])

        self.assertEqual(second[: len(first)], first)

    def test_what_was_found_for_one_question_stands_after_the_history(self, *_):
        def find(messages, query, **_):
            messages.append({"role": "user", "content": f"Found for {query}"})
            return []

        with patch(
            "core.services.llm_helpers.standard_message_helpers"
            ".add_semantic_context_to_messages",
            side_effect=find,
        ):
            self.ask("Summarise the eruption", [])
            second = self.ask("How many died?", [])
            third = self.ask("And the ash?", [])

        self.assertEqual(
            [turn["content"] for turn in second[-2:]],
            ["Found for How many died?", "How many died?"],
        )
        self.assertEqual(third[: len(second) - 2], second[:-2])

    def test_unticked_file_stays_named_on_the_turn_that_read_it(self, *_):
        self.ask("Summarise the eruption", [HELENS["id"]])
        second = self.ask("Were your earlier answers right?", [])

        self.assertEqual(
            second[:2],
            [
                files_read_turn(["mt-st-helens.docx"]),
                {"role": "user", "content": "Summarise the eruption"},
            ],
        )
        self.assertNotIn("57 people", str(second))

    def test_a_model_without_tools_reads_of_earlier_calls_in_words(self, *_):
        self.ask("Draw the eruption", [])
        reply = self.conversation.messages.latest("created_at")
        MessageToolCall.objects.create(
            message=reply,
            tool_call_id="call-1",
            tool_name="change",
            server_slug="dare",
            status="completed",
            round_index=1,
            arguments={"artifact_id": 12},
            result="{}",
            model_text="Saved.",
        )

        for supports_tools in (True, False):
            with self.subTest(supports_tools=supports_tools):
                turns = self.ask("Go on", [], llm=LLM(supports_tools=supports_tools))
                called = [turn for turn in turns if "tool_calls" in turn]
                roles = {turn["role"] for turn in turns}
                self.assertEqual((bool(called), "tool" in roles), (supports_tools,) * 2)
                in_words = "[used tools: change]" in str(turns)
                self.assertEqual(in_words, not supports_tools)


class FileOwnerScopeTests(TestCase):
    def test_file_readers_skip_files_of_other_owners(self):
        reader, sharer, other = (
            get_user_model().objects.create_user(
                email=f"{name}@example.test", password="test-only"
            )
            for name in ("reader", "sharer", "other")
        )
        files = [
            File.active_objects.create(
                user=user, name="talk.mp3", file="files/talk.mp3", media_type="audio"
            )
            for user in (reader, sharer, other)
        ]
        ids = [file.pk for file in files]
        owners = LLMQueryRequest(
            message="Hello",
            user=reader,
            context=ContextConfig(file_owner_id=sharer.pk),
        ).file_owner_ids
        processor = SimpleNamespace(read_file_content=lambda file: "text")

        read = get_full_file_contents.func(ids, owners, processor)
        heard = get_audio_or_video_files.func(ids, owners)

        self.assertCountEqual([item["id"] for item in read], ids[:2])
        self.assertCountEqual(heard, files[:2])


class ReferencedSummaryScopeTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = get_user_model().objects.create_user(
            email="summary-owner@example.com",
            password="x",
        )
        other_user = get_user_model().objects.create_user(
            email="summary-other@example.com",
            password="x",
        )
        owned_conversation = Conversation.active_objects.create(
            user=cls.user,
            conversation_id="summary-owned",
            title="Owned conversation",
        )
        other_conversation = Conversation.active_objects.create(
            user=other_user,
            conversation_id="summary-other",
            title="Other conversation",
        )
        cls.owned_summary = ConversationSummary.active_objects.create(
            conversation=owned_conversation,
            summary="Owned summary text.",
        )
        cls.other_summary = ConversationSummary.active_objects.create(
            conversation=other_conversation,
            summary="Other user's private summary.",
        )

    def test_only_includes_summaries_owned_by_the_current_user(self):
        context = get_referenced_summaries_context.func(
            [self.owned_summary.id, self.other_summary.id],
            self.user.id,
        )

        self.assertIn("Owned summary text.", context)
        self.assertNotIn("Other user's private summary.", context)


class ReferencedConversationContextTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = get_user_model().objects.create_user(
            email="conversation-owner@example.com",
            password="x",
        )
        cls.conversation = Conversation.active_objects.create(
            user=cls.user,
            conversation_id="referenced-conversation",
            title="Referenced conversation",
        )
        Message.active_objects.create(
            conversation=cls.conversation,
            sender_type=SenderType.PLAYER,
            message="What is the answer?",
        )
        Message.active_objects.create(
            conversation=cls.conversation,
            sender_type=SenderType.AI_ASSISTANT,
            message="The answer is 42.",
        )

    def test_formats_referenced_conversation_messages(self):
        context = get_referenced_conversations_context.func(
            [self.conversation.conversation_id],
            self.user.id,
        )

        self.assertIn("Referenced Conversation: Referenced conversation", context)
        self.assertIn("User: What is the answer?", context)
        self.assertIn("Assistant: The answer is 42.", context)
