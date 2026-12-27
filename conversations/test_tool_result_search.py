from asgiref.sync import async_to_sync
from django.test import TransactionTestCase

from conversations.constants import SenderType, ToolCallStatus
from conversations.models import LLM, Conversation, Message, MessageToolCall
from conversations.services.message_query_service import messages_for_display
from conversations.services.tool_result_search import (
    offers_result_search,
    search_tool_results,
)
from core.services.dtos import LLMQueryRequest
from core.services.llm_helpers.history_helpers import get_conversation_history
from skills.services.library import get_skill
from users.models import User


class ToolResultSearchTests(TransactionTestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            email="results@example.test", password=None
        )
        self.chat = self._chat()
        self.first = self._result(
            self.chat, "call-1", "filler " * 700 + "poster walk felt flat"
        )

    def _chat(self):
        return Conversation.active_objects.create(user=self.user, title="Chat")

    def _result(self, chat, call_id, text, tool_name="monid__monid_run"):
        reply = Message.active_objects.create(
            conversation=chat, sender_type=SenderType.AI_ASSISTANT, message="Answer"
        )
        return MessageToolCall.objects.create(
            message=reply,
            tool_call_id=call_id,
            tool_name=tool_name,
            server_slug="monid",
            status=ToolCallStatus.COMPLETED,
            result="{}",
            model_text=text,
        )

    def _offered(self, chat, **fields):
        request = LLMQueryRequest(
            message="Hi", user=self.user, **{"llm": LLM(), **fields}
        )
        return offers_result_search(chat, request)

    def _search(self, **arguments):
        reply = Message.active_objects.create(
            conversation=self.chat, sender_type=SenderType.AI_ASSISTANT, message=""
        )
        return search_tool_results(reply, arguments)

    def test_finds_text_past_what_history_replays(self):
        found = self._search(query="poster walk")["passages"]
        self.assertIn("poster walk felt flat", found[0]["text"])
        self.assertEqual(found[0]["tool_call_id"], "call-1")

    def test_never_reads_another_chat(self):
        self._result(self._chat(), "call-2", "a secret poster walk")
        self.assertEqual(self._search(query="secret")["passages"], [])
        self.assertFalse(self._search(tool_call_id="call-2")["success"])

    def test_a_regenerated_answer_does_not_see_later_turns(self):
        answer = self.first.message
        self._result(self.chat, "call-3", "found much later")
        found = search_tool_results(answer, {"query": "later"})
        self.assertEqual(found["passages"], [])

    def test_reads_on_from_an_offset(self):
        found = self._search(tool_call_id="call-1", offset="4900", query=None)
        self.assertEqual(found["passages"][0]["text"], "poster walk felt flat")
        self.assertFalse(self._search(tool_call_id="call-1", offset=-1)["success"])

    def _replayed(self, chat):
        """The tool results a new turn in this chat sees."""
        for _ in range(2):  # the turn being answered
            Message.active_objects.create(
                conversation=chat, sender_type=SenderType.PLAYER, message="now"
            )
        history = async_to_sync(get_conversation_history)(chat)
        return [turn["content"] for turn in history if turn["role"] == "tool"]

    def test_an_opened_skill_stays_whole_and_is_not_searched(self):
        chat = self._chat()
        call = self._result(chat, "call-5", "a rule " * 700, tool_name="use_skill")
        call.arguments = {"name": "visual"}
        call.save()
        self.assertFalse(self._offered(chat))
        self.assertEqual(self._replayed(chat), [get_skill("visual").text])

    def test_history_replaces_a_long_result_without_loading_it(self):
        self._result(self.chat, "call-4", "a short one")
        texts = self._replayed(self.chat)
        self.assertIn("Full text, 4921 characters", texts[0])
        self.assertIn("tool_call_id: call-1", texts[0])
        self.assertEqual(texts[1], "a short one")

    def test_offered_from_the_first_turn_of_a_connected_chat(self):
        self.assertTrue(self._offered(self._chat(), mcp_server_ids=(1,)))
        self.assertFalse(self._offered(self._chat()))
        self.assertTrue(self._offered(self.chat))

    def test_not_offered_to_a_model_without_tools(self):
        self.assertFalse(self._offered(self.chat, llm=LLM(supports_tools=False)))

    def test_loading_a_chat_leaves_the_full_text_in_the_database(self):
        call = messages_for_display(self.chat).get().mcp_tool_calls.all()[0]
        self.assertIn("model_text", call.get_deferred_fields())
