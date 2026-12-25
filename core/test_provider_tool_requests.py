from types import SimpleNamespace

from asgiref.sync import async_to_sync
from django.test import SimpleTestCase

from conversations.constants import ProviderTool
from core.services.claude_service import TOOL_RELEASE_BETA, ClaudeService
from core.services.llm_service import LLMService
from core.services.llm_utils.stream_processors import ClaudeStreamProcessor
from core.services.provider_tool_requests import (
    REQUEST_FUNCTIONS,
    build_tool_release_turn,
)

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
RELEASED = [*ASKED, build_tool_release_turn({ProviderTool.WEB_SEARCH: SEARCH})]


def claude(takes_tool_releases=True):
    service = ClaudeService.__new__(ClaudeService)
    service.model = "claude-haiku-5-5"
    service.takes_tool_releases = takes_tool_releases
    service.capabilities = SimpleNamespace(
        supports_temperature=False,
        supports_adaptive_thinking=False,
        resolve_effort=lambda effort: None,
    )
    return service


class HeldToolTests(SimpleTestCase):
    def test_other_providers_get_the_tool_only_once_it_is_released(self):
        for service in (SimpleNamespace(), claude(takes_tool_releases=False)):
            offered = LLMService._offer_released_tools
            self.assertEqual(offered(service, ASKED, None), (ASKED, None))
            self.assertEqual(offered(service, RELEASED, None), (ASKED, [SEARCH]))

    def test_claude_gets_the_tool_after_the_results_and_nothing_else_changes(self):
        def sent(messages):
            service = claude()
            messages, tools = LLMService._offer_released_tools(
                service, messages, [REQUEST_FUNCTIONS[ProviderTool.WEB_SEARCH]]
            )
            return service._build_stream_params(messages, 100, 0.7, None, tools)

        before, after = sent(ASKED), sent(RELEASED)
        # Until then the provider has not heard of the tool, so it cannot run.
        self.assertNotIn("web_search_20250305", str(before))
        self.assertNotIn("extra_headers", before)

        self.assertEqual(before["tools"], after["tools"])
        self.assertEqual(before["messages"], after["messages"][:-1])
        release = after["messages"][-1]
        self.assertEqual(release["role"], "system")
        self.assertEqual(
            release["content"][0]["tool"],
            {"type": "tool_definition", "definition": SEARCH},
        )
        self.assertEqual(after["extra_headers"]["anthropic-beta"], TOOL_RELEASE_BETA)


def block(kind, **fields):
    started = SimpleNamespace(
        type=kind, model_dump=lambda **_: {"type": kind, **fields}
    )
    vars(started).update(fields)
    return [
        SimpleNamespace(type="content_block_start", index=0, content_block=started),
        SimpleNamespace(type="content_block_stop"),
    ]


class ClaudeCodeRunTests(SimpleTestCase):
    def usage(self, *blocks, stop_reason, waiting=()):
        async def read():
            async def stream():
                for event in sum(blocks, []):
                    yield event
                yield SimpleNamespace(
                    type="message_delta",
                    delta=SimpleNamespace(stop_reason=stop_reason),
                    usage=SimpleNamespace(output_tokens=1),
                )

            events = ClaudeStreamProcessor.process_stream(stream(), waiting)
            return [event.usage async for event in events if event.usage][-1]

        return async_to_sync(read)()

    def test_code_called_beside_our_tool_is_reported_once_it_has_run(self):
        asked = self.usage(
            block(
                "server_tool_use",
                id="s1",
                name="code_execution",
                input={"code": "print(1)"},
            ),
            block("tool_use", id="t1", name="find_park"),
            stop_reason="tool_use",
        )
        self.assertNotIn("provider_tool_calls", asked)

        ran = self.usage(
            block(
                "code_execution_tool_result",
                tool_use_id="s1",
                content={
                    "type": "code_execution_result",
                    "stdout": "1",
                    "return_code": 0,
                    "content": [{"type": "code_execution_output", "file_id": "f1"}],
                },
            ),
            stop_reason="end_turn",
            waiting=asked["waiting_server_calls"],
        )
        (call,) = ran["provider_tool_calls"]
        self.assertEqual(call["status"], "completed")
        self.assertEqual(call["result"], {"code": "print(1)", "logs": "1"})
        self.assertEqual(ran["sandbox_output_file_ids"], ["f1"])
