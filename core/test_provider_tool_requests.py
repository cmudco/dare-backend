from types import SimpleNamespace

from django.test import SimpleTestCase

from conversations.constants import ProviderTool
from core.services.claude_service import TOOL_RELEASE_BETA, ClaudeService
from core.services.llm_service import LLMService
from core.services.llm_utils.provider_message_converters import ClaudeMessageConverter
from core.services.provider_tool_requests import HeldTool, build_tool_release_turn

SEARCH = {"type": "web_search_20250305", "name": "web_search"}
ASKED = [
    {"role": "user", "content": "Look it up"},
    {
        "role": "assistant",
        "content": "",
        "tool_calls": [
            {"id": "c1", "function": {"name": "use_web_search", "arguments": "{}"}}
        ],
    },
    {"role": "tool", "tool_call_id": "c1", "name": "use_web_search", "content": "ok"},
]
RELEASED = [*ASKED, build_tool_release_turn([ProviderTool.WEB_SEARCH])]


class HeldToolTests(SimpleTestCase):
    def offered(self, messages, *, in_messages):
        prepared = SimpleNamespace(
            held_tools={ProviderTool.WEB_SEARCH: HeldTool(SEARCH)},
            ai_service=SimpleNamespace(takes_tool_releases=in_messages),
        )
        return LLMService._offer_held_tools(prepared, messages, [])

    def test_other_providers_get_the_tool_only_once_it_is_released(self):
        self.assertEqual(self.offered(ASKED, in_messages=False), (ASKED, []))
        self.assertEqual(self.offered(RELEASED, in_messages=False), (ASKED, [SEARCH]))

    def test_claude_keeps_one_tool_list_and_is_told_in_the_messages(self):
        before, listed_before = self.offered(ASKED, in_messages=True)
        after, listed_after = self.offered(RELEASED, in_messages=True)
        self.assertEqual(listed_before, listed_after)
        self.assertTrue(listed_after[0]["defer_loading"])

        _, sent_before = ClaudeMessageConverter.convert(before)
        _, sent_after = ClaudeMessageConverter.convert(after)
        # The release follows the tool results and changes nothing before it.
        self.assertEqual(sent_after[:-1], sent_before)
        self.assertEqual(sent_after[-1]["role"], "system")
        self.assertEqual(
            sent_after[-1]["content"][0]["tool"],
            {"type": "tool_reference", "name": "web_search"},
        )

        llm = SimpleNamespace(
            identifier="claude-haiku-5-5", provider="claude", is_reasoning=False
        )
        with self.subTest("the beta is asked for only when a tool is held"):
            service = ClaudeService.__new__(ClaudeService)
            service.model = llm.identifier
            service.capabilities = SimpleNamespace(
                supports_temperature=False,
                supports_adaptive_thinking=False,
                resolve_effort=lambda effort: None,
            )
            params = service._build_stream_params(after, 100, 0.7, None, listed_after)
            self.assertEqual(
                params["extra_headers"]["anthropic-beta"], TOOL_RELEASE_BETA
            )
            plain = service._build_stream_params(ASKED, 100, 0.7, None, [SEARCH])
            self.assertNotIn("extra_headers", plain)
