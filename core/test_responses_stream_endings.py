from types import SimpleNamespace

from asgiref.sync import async_to_sync
from django.test import SimpleTestCase
from google.genai.types import FinishReason

from core.services.dtos.stream_event_dto import StreamEventKind
from core.services.llm_utils.stream_processors import (
    ClaudeStreamProcessor,
    GeminiStreamProcessor,
    OpenAIStreamProcessor,
)


def _stream(*chunks):
    async def gen():
        for chunk in chunks:
            yield chunk

    return gen()


def _ending(kind, reason=None, error=None):
    return SimpleNamespace(
        type=kind,
        response=SimpleNamespace(
            usage=SimpleNamespace(input_tokens=40, output_tokens=2048),
            incomplete_details=SimpleNamespace(reason=reason) if reason else None,
            error=SimpleNamespace(message=error) if error else None,
        ),
    )


def _run(*chunks):
    async def collect():
        return [
            event
            async for event in OpenAIStreamProcessor.process_responses_api_stream(
                _stream(*chunks)
            )
        ]

    events = async_to_sync(collect)()
    usage = [e.usage for e in events if e.kind == StreamEventKind.USAGE]
    return _told(events), usage


def _told(events):
    """The text, and whether the model had to stop at its token limit."""
    text = "".join(e.text for e in events if e.kind == StreamEventKind.TEXT_DELTA)
    return text, StreamEventKind.OUT_OF_TOKENS in [e.kind for e in events]


class ResponsesStreamEndingTests(SimpleTestCase):
    def test_out_of_tokens_is_told_apart_from_the_text_and_billed(self):
        told, usage = _run(
            SimpleNamespace(type="response.output_text.delta", delta="Partial"),
            _ending("response.incomplete", reason="max_output_tokens"),
        )

        self.assertEqual(told, ("Partial", True))
        self.assertEqual(usage[0]["output_tokens"], 2048)

    def test_failed_response_surfaces_the_provider_error(self):
        told, _ = _run(_ending("response.failed", error="server overloaded"))

        self.assertEqual(told, ("Error: server overloaded", False))

    def test_reasoning_summary_stays_out_of_the_answer(self):
        told, _ = _run(
            SimpleNamespace(
                type="response.reasoning_summary_text.delta", delta="Weighing it"
            ),
            SimpleNamespace(type="response.output_text.delta", delta="Done"),
        )

        self.assertEqual(told, ("Done", False))


def _collect(processor, *chunks):
    async def collect():
        return [event async for event in processor(_stream(*chunks))]

    return async_to_sync(collect)()


def _chat_chunk(content=None, finish_reason=None):
    return SimpleNamespace(
        choices=[
            SimpleNamespace(
                delta=SimpleNamespace(content=content, tool_calls=None),
                finish_reason=finish_reason,
            )
        ],
        usage=None,
    )


_CLAUDE_CUT = SimpleNamespace(
    type="message_delta",
    delta=SimpleNamespace(stop_reason="max_tokens"),
    usage=SimpleNamespace(output_tokens=256),
)


class OutOfTokensAcrossProvidersTests(SimpleTestCase):
    def test_chat_completions_length_stop(self):
        events = _collect(
            OpenAIStreamProcessor.process_chat_completion_stream,
            _chat_chunk("Partial"),
            _chat_chunk(finish_reason="length"),
        )

        self.assertEqual(_told(events), ("Partial", True))

    def test_chat_completions_normal_stop_adds_nothing(self):
        events = _collect(
            OpenAIStreamProcessor.process_chat_completion_stream,
            _chat_chunk("Done"),
            _chat_chunk(finish_reason="stop"),
        )

        self.assertEqual(_told(events), ("Done", False))

    def test_claude_max_tokens_stop(self):
        events = _collect(ClaudeStreamProcessor.process_stream, _CLAUDE_CUT)

        self.assertEqual(_told(events), ("", True))

    def test_a_call_that_claude_leaves_open_is_still_heard_of(self):
        block = {"type": "tool_use", "id": "toolu_1", "name": "make", "input": {}}
        events = _collect(
            ClaudeStreamProcessor.process_stream,
            SimpleNamespace(
                type="content_block_start",
                index=0,
                content_block=SimpleNamespace(**block, model_dump=lambda **_: block),
            ),
            _CLAUDE_CUT,
        )

        [call] = [event.tool_call for event in events if event.tool_call]
        self.assertEqual((call.id, call.name, call.arguments), ("toolu_1", "make", ""))
        # Its result needs the call that it belongs to.
        self.assertIn(block, [event.provider_content_block for event in events])

    def test_gemini_max_tokens_with_no_text_parts(self):
        events = _collect(
            GeminiStreamProcessor.process_stream,
            SimpleNamespace(
                candidates=[
                    SimpleNamespace(
                        finish_reason=FinishReason.MAX_TOKENS,
                        content=SimpleNamespace(parts=None),
                    )
                ],
                usage_metadata=None,
            ),
        )

        self.assertEqual(_told(events), ("", True))

    def test_gemini_thinking_stays_out_of_the_answer(self):
        events = _collect(
            GeminiStreamProcessor.process_stream,
            SimpleNamespace(
                candidates=[
                    SimpleNamespace(
                        finish_reason=None,
                        content=SimpleNamespace(
                            parts=[
                                SimpleNamespace(text="Weighing it", thought=True),
                                SimpleNamespace(text="Done", thought=None),
                            ]
                        ),
                    )
                ],
                usage_metadata=None,
            ),
        )

        self.assertEqual(_told(events), ("Done", False))
