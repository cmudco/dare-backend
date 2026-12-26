"""
Stream processing utilities for LLM providers.

This module normalizes every provider's SDK stream into a sequence of
``LLMStreamEvent`` (text deltas, tool-call lifecycle, usage frames).
Tool calls are surfaced the moment the provider reveals them —
``TOOL_CALL_START`` as soon as the name is known, ``TOOL_CALL_ARGS_DELTA``
while arguments stream, ``TOOL_CALL_READY`` once complete — instead of
being buried in a final usage dict. Includes extraction of web search
sources/citations when web search is enabled.
"""

import base64
import json
import logging
from copy import deepcopy
from typing import AsyncGenerator, Dict, List, Optional, Sequence

from core.services.code_sandbox import (
    ANTHROPIC_CODE_EXECUTION_SUBTOOLS,
    ANTHROPIC_PROVIDER,
    OPENAI_CONTAINER_FEE,
    OPENAI_PROVIDER,
    SANDBOX_TOOL_NAME,
)
from core.services.dtos.stream_event_dto import LLMStreamEvent, StreamEventKind
from core.services.dtos.tool_dto import ToolCallRequest

from .usage_extractors import (
    ClaudeUsageExtractor,
    GeminiUsageExtractor,
    OpenAIUsageExtractor,
)
from .web_search_extractors import (
    ClaudeWebSearchExtractor,
    GeminiWebSearchExtractor,
    OpenAIWebSearchExtractor,
)

WEB_FETCH_PREVIEW_CHARS = 4000
OUT_OF_TOKENS_NOTE = (
    "_The response stopped because the model ran out of output tokens. "
    "Raise Max Tokens in this chat's settings and try again._"
)
OUT_OF_TOKENS_REASON = (
    "The model ran out of output tokens: the reply reached this chat's Max Tokens."
)
logger = logging.getLogger(__name__)


def _out_of_tokens_event(wrote_text: bool) -> LLMStreamEvent:
    """The note shown when a provider stops at the output-token limit."""
    return LLMStreamEvent.cut_short(
        ("\n\n" if wrote_text else "") + OUT_OF_TOKENS_NOTE, OUT_OF_TOKENS_REASON
    )


def _safe_get(obj, attr: str, default=None):
    if isinstance(obj, dict):
        return obj.get(attr, default)
    return getattr(obj, attr, default)


def _safe_to_dict(obj):
    if isinstance(obj, dict):
        return obj
    if hasattr(obj, "model_dump"):
        return obj.model_dump()
    if hasattr(obj, "dict"):
        return obj.dict()
    return obj


def _provider_replay_block(obj) -> Dict:
    """Return a detached JSON-shaped copy of a provider content block."""
    if isinstance(obj, dict):
        return deepcopy(obj)
    if hasattr(obj, "model_dump"):
        try:
            return obj.model_dump(mode="json", exclude_none=True)
        except TypeError:
            return obj.model_dump()
    if hasattr(obj, "dict"):
        try:
            return obj.dict(exclude_none=True)
        except TypeError:
            return obj.dict()
    return {"type": _safe_get(obj, "type", "")}


def _sanitize_web_fetch_result(block) -> Dict:
    """Build a compact, persistence-safe result for Anthropic web fetch."""
    content = _safe_get(block, "content")
    content_type = _safe_get(content, "type")
    result = {
        "type": _safe_get(block, "type"),
        "url": _safe_get(content, "url"),
        "title": _safe_get(_safe_get(content, "content"), "title"),
        "retrieved_at": _safe_get(content, "retrieved_at"),
        "error_code": _safe_get(content, "error_code"),
        "result_content_type": _safe_get(_safe_get(content, "content"), "type"),
    }

    if content_type != "web_fetch_result":
        result["content_type"] = content_type
        return {key: value for key, value in result.items() if value is not None}

    document = _safe_get(content, "content")
    source = _safe_get(document, "source")
    source_data = _safe_get(source, "data")

    result.update(
        {
            "content_type": content_type,
            "source_type": _safe_get(source, "type"),
            "media_type": _safe_get(source, "media_type"),
        }
    )

    if isinstance(source_data, str):
        result["content_size"] = len(source_data)
        if _safe_get(source, "type") == "base64":
            result["content_preview"] = "[base64 content omitted]"
            result["truncated"] = True
        else:
            result["content_preview"] = source_data[:WEB_FETCH_PREVIEW_CHARS]
            result["truncated"] = len(source_data) > WEB_FETCH_PREVIEW_CHARS

    return {key: value for key, value in result.items() if value is not None}


def _sanitize_web_search_result(block) -> Dict:
    """Build a compact, persistence-safe result for Anthropic web search.

    ``encrypted_content`` is dropped: it is only replayable inside the
    original response, and titles + URLs are what a later turn needs to
    know the search actually returned something.
    """
    content = _safe_get(block, "content")
    if not isinstance(content, list):
        return {
            "type": _safe_get(block, "type"),
            "error_code": _safe_get(content, "error_code") or "unknown_error",
        }

    results = []
    for item in content:
        if _safe_get(item, "type") != "web_search_result":
            continue
        entry = {
            "title": _safe_get(item, "title"),
            "url": _safe_get(item, "url"),
            "page_age": _safe_get(item, "page_age"),
        }
        results.append({key: value for key, value in entry.items() if value})
    return {"type": _safe_get(block, "type"), "results": results}


def _merge_provider_tool_calls(
    tool_calls: List[Dict], results: List[Dict]
) -> List[Dict]:
    results_by_id = {
        result.get("tool_call_id"): result
        for result in results
        if result.get("tool_call_id")
    }
    merged = []
    for tool_call in tool_calls:
        result = results_by_id.get(tool_call.get("id"))
        merged.append(
            {
                **tool_call,
                "result": result.get("result") if result else None,
                "status": (
                    "failed"
                    if result and result.get("result", {}).get("error_code")
                    else "completed"
                ),
            }
        )
    return merged


def _extract_gemini_url_metadata(candidate) -> List[Dict]:
    """Extract URL Context metadata from a Gemini candidate."""
    metadata = _safe_get(candidate, "url_context_metadata") or _safe_get(
        candidate, "urlContextMetadata"
    )
    if not metadata:
        return []

    metadata_dict = _safe_to_dict(metadata)
    url_items = _safe_get(metadata_dict, "url_metadata") or _safe_get(
        metadata_dict, "urlMetadata", []
    )

    results = []
    for item in url_items or []:
        item_dict = _safe_to_dict(item)
        retrieved_url = _safe_get(item_dict, "retrieved_url") or _safe_get(
            item_dict, "retrievedUrl"
        )
        retrieval_status = _safe_get(item_dict, "url_retrieval_status") or _safe_get(
            item_dict, "urlRetrievalStatus"
        )
        retrieval_status = getattr(retrieval_status, "value", retrieval_status)
        if not retrieved_url and not retrieval_status:
            continue

        results.append(
            {
                "url": retrieved_url,
                "retrieval_status": retrieval_status,
                "content_type": "url_context_result",
                "type": "url_context_result",
            }
        )

    return results


def _build_gemini_url_context_tool_calls(results: List[Dict]) -> List[Dict]:
    """Convert Gemini URL metadata into persisted provider tool calls."""
    tool_calls = []
    for index, result in enumerate(results):
        status = result.get("retrieval_status")
        is_success = status == "URL_RETRIEVAL_STATUS_SUCCESS"
        tool_calls.append(
            {
                "id": f"gemini-url-context-{index + 1}",
                "name": "url_context",
                "arguments": json.dumps({"url": result.get("url")}),
                "provider": "gemini",
                "result": {
                    **result,
                    "error_code": None if is_success else status,
                },
                "status": "completed" if is_success else "failed",
            }
        )
    return tool_calls


class OpenAIStreamProcessor:
    """OpenAI-specific stream processing."""

    @staticmethod
    async def process_chat_completion_stream(
        response,
    ) -> AsyncGenerator[LLMStreamEvent, None]:
        """
        Process OpenAI chat completion stream.

        Tool-call lifecycle: START is emitted at the first delta that carries
        the function name; READY when the provider reports
        ``finish_reason == "tool_calls"`` (with an end-of-stream fallback).

        Args:
            response: OpenAI chat completion stream

        Yields:
            LLMStreamEvent
        """
        current_tool_calls: Dict[int, Dict[str, str]] = {}  # by delta index
        started_indexes = set()
        ready_indexes = set()
        # Gateway Gemini searches through web_search_options on this path.
        grounding_extractor = GeminiWebSearchExtractor()
        sources_sent = 0

        def _ready_events(indexes):
            for idx in sorted(indexes):
                if idx in ready_indexes:
                    continue
                ready_indexes.add(idx)
                call = current_tool_calls[idx]
                yield LLMStreamEvent.tool_call_ready(
                    ToolCallRequest(
                        id=call["id"], name=call["name"], arguments=call["arguments"]
                    )
                )

        wrote_text = False

        async for chunk in response:
            choice = chunk.choices[0] if chunk.choices else None

            if choice and choice.delta.content:
                wrote_text = True
                yield LLMStreamEvent.text_delta(choice.delta.content)

            if choice and choice.delta.tool_calls:
                for tc in choice.delta.tool_calls:
                    idx = tc.index
                    if idx not in current_tool_calls:
                        current_tool_calls[idx] = {
                            "id": tc.id or "",
                            "name": (
                                tc.function.name
                                if tc.function and tc.function.name
                                else ""
                            ),
                            "arguments": "",
                        }
                    call = current_tool_calls[idx]
                    if tc.id and not call["id"]:
                        call["id"] = tc.id
                    if tc.function and tc.function.name and not call["name"]:
                        call["name"] = tc.function.name
                    if idx not in started_indexes and call["name"]:
                        started_indexes.add(idx)
                        yield LLMStreamEvent.tool_call_start(call["id"], call["name"])
                    if tc.function and tc.function.arguments:
                        call["arguments"] += tc.function.arguments
                        yield LLMStreamEvent.tool_call_args_delta(
                            call["id"], tc.function.arguments, len(call["arguments"])
                        )

            if choice and choice.finish_reason == "tool_calls":
                for event in _ready_events(current_tool_calls.keys()):
                    yield event

            grounding_extractor.process_gateway_chunk(chunk)
            if choice and choice.finish_reason == "length":
                yield _out_of_tokens_event(wrote_text)

            usage = OpenAIUsageExtractor.extract_from_chat_completion(chunk)
            if usage:
                sources = grounding_extractor.get_sources()
                if sources:
                    usage["web_search_sources"] = sources
                    sources_sent = len(sources)
                yield LLMStreamEvent.usage_frame(usage)

        # Fallback: providers that never send finish_reason == "tool_calls"
        for event in _ready_events(current_tool_calls.keys()):
            yield event

        sources = grounding_extractor.get_sources()
        if len(sources) > sources_sent:
            yield LLMStreamEvent.usage_frame({"web_search_sources": sources})

    @staticmethod
    async def process_responses_api_stream(
        response,
    ) -> AsyncGenerator[LLMStreamEvent, None]:
        """
        Process OpenAI Responses API stream.

        Text, thinking summaries and function tool calls are yielded as they
        arrive. Tool calls use the same start/args/ready trio the Chat
        Completions processor emits, so the downstream tool loop stays
        provider-agnostic. Web search sources and sandbox runs ride on the
        final usage frame.

        Args:
            response: OpenAI Responses API stream

        Yields:
            LLMStreamEvent
        """
        web_search_extractor = OpenAIWebSearchExtractor()
        sandbox_calls: List[Dict] = []
        sandbox_containers = set()
        hosted_tool_ran = False
        wrote_text = False
        thinking_gap = ""

        async for chunk in response:
            kind = getattr(chunk, "type", None)
            if kind is None:
                continue

            web_search_extractor.process_chunk(chunk)

            if kind == "response.output_text.delta" and chunk.delta:
                wrote_text = True
                yield LLMStreamEvent.text_delta(chunk.delta)

            elif kind == "response.reasoning_summary_text.delta" and chunk.delta:
                yield LLMStreamEvent.thinking_delta(thinking_gap + chunk.delta)
                thinking_gap = ""

            elif kind == "response.reasoning_summary_part.done":
                # Each summary part opens with its own heading.
                thinking_gap = "\n\n"

            # Emitting finished items here rather than at response.completed
            # also covers incomplete responses (e.g. max_output_tokens hit
            # mid-turn), which never send that event.
            elif kind == "response.output_item.done":
                item = chunk.item
                if item.type in ("web_search_call", "code_interpreter_call"):
                    hosted_tool_ran = True
                if item.type == "function_call":
                    for event in _function_call_events(item):
                        yield event
                elif item.type == "code_interpreter_call":
                    sandbox_containers.add(item.container_id)
                    sandbox_calls.append(_sandbox_tool_call(item))

            elif kind in ("response.failed", "error"):
                # A failed response carries the error; a bare error event is one.
                error = chunk.response.error if kind == "response.failed" else chunk
                message = getattr(error, "message", None) or "the provider failed"
                yield LLMStreamEvent.provider_failure(message)

            elif kind in ("response.completed", "response.incomplete"):
                # Reasoning models can spend the whole output budget thinking
                # and searching, ending incomplete with no answer at all.
                details = getattr(chunk.response, "incomplete_details", None)
                if getattr(details, "reason", None) == "max_output_tokens":
                    yield _out_of_tokens_event(wrote_text)

                usage = OpenAIUsageExtractor.extract_from_responses_api(chunk) or {}
                sources = web_search_extractor.get_sources()
                if sources:
                    usage["web_search_sources"] = sources
                if hosted_tool_ran:
                    # A search the answer never cites leaves no sources behind.
                    usage["hosted_tool_ran"] = True
                if sandbox_calls:
                    usage["provider_tool_calls"] = sandbox_calls
                    usage["sandbox_fee"] = float(
                        OPENAI_CONTAINER_FEE * len(sandbox_containers)
                    )
                    citations = _sandbox_file_citations(chunk.response)
                    if citations:
                        usage["sandbox_citations"] = citations

                yield LLMStreamEvent.usage_frame(usage)


def _function_call_events(item) -> List[LLMStreamEvent]:
    """
    The start/args/ready trio for a finished Responses API function call.

    The item arrives with its arguments fully accumulated, so the whole
    lifecycle collapses into one point.
    """
    # call_id is what a follow-up turn must echo back; id names the output item.
    call_id = item.call_id or item.id
    arguments = item.arguments or ""

    events = [LLMStreamEvent.tool_call_start(call_id, item.name)]
    if arguments:
        events.append(
            LLMStreamEvent.tool_call_args_delta(call_id, arguments, len(arguments))
        )
    events.append(
        LLMStreamEvent.tool_call_ready(
            ToolCallRequest(id=call_id, name=item.name, arguments=arguments)
        )
    )
    return events


# Persisted sandbox output is for display, not replay; cap what a loop can print.
SANDBOX_LOG_LIMIT = 8000


def _sandbox_tool_call(item) -> Dict:
    """An OpenAI code_interpreter_call as a provider-executed tool call."""
    logs = "\n".join(
        output.logs
        for output in item.outputs or []
        if output.type == "logs" and output.logs
    )
    return {
        "id": item.id,
        "provider": OPENAI_PROVIDER,
        "name": SANDBOX_TOOL_NAME,
        "arguments": {"code": item.code or ""},
        "result": {"code": item.code or "", "logs": logs[:SANDBOX_LOG_LIMIT]},
        "status": "completed" if item.status == "completed" else "failed",
    }


def _sandbox_file_citations(response) -> List[Dict]:
    """Files the model cited from its container, in answer order."""
    citations = []
    for item in response.output:
        if item.type != "message":
            continue
        for part in item.content:
            for annotation in getattr(part, "annotations", None) or []:
                if annotation.type == "container_file_citation":
                    citations.append(
                        {
                            "container_id": annotation.container_id,
                            "file_id": annotation.file_id,
                            "filename": annotation.filename,
                        }
                    )
    return citations


_CLAUDE_SANDBOX_RESULT_TYPES = tuple(
    f"{name}_tool_result" for name in ANTHROPIC_CODE_EXECUTION_SUBTOOLS
)


def _claude_sandbox_call(call: Dict, result: Optional[Dict]) -> Dict:
    """A Claude code execution step as a provider-executed sandbox call.

    Python and Bash steps show what ran and what it printed; file steps show the
    file Claude wrote (usually the script it then runs).
    """
    try:
        arguments = json.loads(call.get("arguments") or "{}")
    except (TypeError, ValueError):
        arguments = {}
    result = result or {}
    if call["name"] in ("code_execution", "bash_code_execution"):
        code = arguments.get("code") or arguments.get("command") or ""
        logs = "\n".join(
            part for part in (result.get("stdout"), result.get("stderr")) if part
        )
    else:
        header = f"# {arguments.get('command', '')} {arguments.get('path', '')}"
        body = arguments.get("file_text") or arguments.get("new_str") or ""
        code = f"{header.rstrip()}\n{body}".rstrip()
        logs = result.get("content") if isinstance(result.get("content"), str) else ""
    failed = (
        not result
        or str(result.get("type", "")).endswith("_error")
        or (result.get("return_code") or 0) != 0
    )
    return {
        "id": call["id"],
        "provider": ANTHROPIC_PROVIDER,
        "name": SANDBOX_TOOL_NAME,
        "arguments": {"code": code},
        "result": {"code": code, "logs": (logs or "")[:SANDBOX_LOG_LIMIT]},
        "status": "failed" if failed else "completed",
    }


def _claude_sandbox_output_file_ids(sandbox_results: Dict[str, Dict]) -> List[str]:
    """Ids of the files Claude left in its output folder, in run order."""
    return [
        output["file_id"]
        for result in sandbox_results.values()
        for output in result.get("content") or []
        if isinstance(output, dict)
        and output.get("type")
        in ("code_execution_output", "bash_code_execution_output")
        and output.get("file_id")
    ]


class ClaudeStreamProcessor:
    """Claude-specific stream processing."""

    @staticmethod
    async def process_stream(
        response, waiting_calls: Sequence[Dict] = ()
    ) -> AsyncGenerator[LLMStreamEvent, None]:
        """
        Process Claude message stream.

        Tool-call lifecycle: Claude announces the tool name and id at
        ``content_block_start``, so START fires before any arguments stream —
        the earliest "the model is writing a tool call" signal of any provider.
        Provider-executed tools (server_tool_use, web fetch) stay inside the
        usage frame under 'provider_tool_calls'.

        Args:
            response: Claude message stream
            waiting_calls: Claude's own calls from the last response, whose
                results open this one.

        Yields:
            LLMStreamEvent
        """
        usage_extractor = ClaudeUsageExtractor()
        web_search_extractor = ClaudeWebSearchExtractor()
        provider_tool_calls = list(waiting_calls)
        provider_tool_results = []
        current_tool_call = None
        current_provider_tool_call = None
        current_thinking_block = None
        current_replay_block = None
        current_replay_block_index = None
        current_replay_input_json = ""
        provider_tool_calls_yielded = False
        wrote_text = False
        sandbox_results: Dict[str, Dict] = {}

        def merged_provider_tool_calls() -> List[Dict]:
            return [
                (
                    _claude_sandbox_call(call, sandbox_results.get(call["id"]))
                    if call["name"] in ANTHROPIC_CODE_EXECUTION_SUBTOOLS
                    else call
                )
                for call in _merge_provider_tool_calls(
                    provider_tool_calls, provider_tool_results
                )
            ]

        async for event in response:
            # Handle content block start (for tool use and web search results)
            if event.type == "content_block_start":
                if hasattr(event, "content_block"):
                    block = event.content_block
                    current_replay_block = _provider_replay_block(block)
                    current_replay_block_index = getattr(event, "index", 0)
                    current_replay_input_json = ""
                    if block.type == "thinking":
                        current_thinking_block = {
                            "type": "thinking",
                            "thinking": getattr(block, "thinking", "") or "",
                            "signature": getattr(block, "signature", "") or "",
                        }
                    elif block.type == "redacted_thinking":
                        current_thinking_block = {
                            "type": "redacted_thinking",
                            "data": getattr(block, "data", "") or "",
                        }
                    elif block.type == "tool_use":
                        current_tool_call = {
                            "id": block.id,
                            "name": block.name,
                            "arguments": "",
                        }
                        yield LLMStreamEvent.tool_call_start(block.id, block.name)
                    elif block.type == "server_tool_use":
                        current_provider_tool_call = {
                            "id": block.id,
                            "name": block.name,
                            "arguments": (
                                json.dumps(_safe_to_dict(_safe_get(block, "input", {})))
                                if _safe_get(block, "input", None)
                                else ""
                            ),
                            "provider": "anthropic",
                        }
                    elif block.type == "web_fetch_tool_result":
                        provider_tool_results.append(
                            {
                                "tool_call_id": _safe_get(block, "tool_use_id"),
                                "result": _sanitize_web_fetch_result(block),
                            }
                        )
                    elif block.type == "web_search_tool_result":
                        provider_tool_results.append(
                            {
                                "tool_call_id": _safe_get(block, "tool_use_id"),
                                "result": _sanitize_web_search_result(block),
                            }
                        )
                    elif block.type in _CLAUDE_SANDBOX_RESULT_TYPES:
                        sandbox_results[_safe_get(block, "tool_use_id")] = (
                            _safe_to_dict(_safe_get(block, "content", {}))
                        )
                    # Extract web search sources from tool result blocks
                    web_search_extractor.process_event(event)

            # Handle text deltas
            elif event.type == "content_block_delta":
                delta_type = getattr(event.delta, "type", None)
                if delta_type == "thinking_delta" and hasattr(event.delta, "thinking"):
                    if current_thinking_block is not None:
                        current_thinking_block["thinking"] += event.delta.thinking
                    if current_replay_block is not None:
                        current_replay_block["thinking"] = (
                            current_replay_block.get("thinking", "")
                            + event.delta.thinking
                        )
                    yield LLMStreamEvent.thinking_delta(event.delta.thinking)
                elif delta_type == "signature_delta" and hasattr(
                    event.delta, "signature"
                ):
                    if current_thinking_block is not None:
                        current_thinking_block["signature"] = event.delta.signature
                    if current_replay_block is not None:
                        current_replay_block["signature"] = event.delta.signature
                elif hasattr(event.delta, "text"):
                    if current_replay_block is not None:
                        current_replay_block["text"] = (
                            current_replay_block.get("text", "") + event.delta.text
                        )
                    wrote_text = True
                    yield LLMStreamEvent.text_delta(event.delta.text)
                # Handle tool input JSON delta
                elif hasattr(event.delta, "partial_json"):
                    current_replay_input_json += event.delta.partial_json
                    if current_tool_call:
                        current_tool_call["arguments"] += event.delta.partial_json
                        yield LLMStreamEvent.tool_call_args_delta(
                            current_tool_call["id"],
                            event.delta.partial_json,
                            len(current_tool_call["arguments"]),
                        )
                    elif current_provider_tool_call:
                        current_provider_tool_call[
                            "arguments"
                        ] += event.delta.partial_json
                elif delta_type == "citations_delta":
                    web_search_extractor.process_citation(event.delta.citation)
                    if current_replay_block is not None:
                        citation = _safe_to_dict(getattr(event.delta, "citation", {}))
                        current_replay_block.setdefault("citations", []).append(
                            citation
                        )

            # Handle content block stop (finalize tool call)
            elif event.type == "content_block_stop":
                if current_thinking_block is not None:
                    if current_thinking_block["type"] == "redacted_thinking":
                        yield LLMStreamEvent.redacted_thinking_block_ready(
                            current_thinking_block["data"]
                        )
                    else:
                        yield LLMStreamEvent.thinking_block_ready(
                            current_thinking_block["thinking"],
                            current_thinking_block["signature"],
                        )
                    current_thinking_block = None
                if current_tool_call:
                    yield LLMStreamEvent.tool_call_ready(
                        ToolCallRequest(
                            id=current_tool_call["id"],
                            name=current_tool_call["name"],
                            arguments=current_tool_call["arguments"],
                        )
                    )
                    current_tool_call = None
                if current_provider_tool_call:
                    provider_tool_calls.append(current_provider_tool_call)
                    current_provider_tool_call = None
                if current_replay_block is not None:
                    if current_replay_input_json:
                        try:
                            current_replay_block["input"] = json.loads(
                                current_replay_input_json
                            )
                        except (TypeError, ValueError):
                            logger.warning(
                                "Could not parse Claude tool input for exact replay"
                            )
                    yield LLMStreamEvent.provider_content_block_ready(
                        current_replay_block,
                        current_replay_block_index or 0,
                    )
                    current_replay_block = None
                    current_replay_block_index = None
                    current_replay_input_json = ""

            # Extract input tokens from message start
            elif event.type == "message_start":
                usage_extractor.extract_from_message_start(event)
                provisional = usage_extractor.provisional_usage()
                if provisional:
                    yield LLMStreamEvent.usage_frame(provisional)

            # Extract usage from message delta
            elif event.type == "message_delta":
                usage = usage_extractor.extract_from_message_delta(event) or {}
                stop_reason = getattr(event.delta, "stop_reason", None)
                if stop_reason:
                    usage["stop_reason"] = stop_reason
                    logger.info(
                        "[ClaudeStreamProcessor] stream stopped: reason=%s, "
                        "output_tokens=%s",
                        stop_reason,
                        usage.get("output_tokens"),
                    )
                if stop_reason == "max_tokens":
                    yield _out_of_tokens_event(wrote_text)

                if stop_reason == "tool_use":
                    # Claude called its own tool together with one of ours. It runs
                    # once our results are back, if nothing else is sent with them.
                    answered = {
                        *sandbox_results,
                        *(result["tool_call_id"] for result in provider_tool_results),
                    }
                    if waiting := [
                        call
                        for call in provider_tool_calls
                        if call["id"] not in answered
                    ]:
                        usage["waiting_server_calls"] = waiting
                        provider_tool_calls = [
                            call for call in provider_tool_calls if call not in waiting
                        ]
                if provider_tool_calls:
                    usage["provider_tool_calls"] = merged_provider_tool_calls()
                    provider_tool_calls_yielded = True
                output_file_ids = _claude_sandbox_output_file_ids(sandbox_results)
                if output_file_ids:
                    usage["sandbox_output_file_ids"] = output_file_ids
                container = _safe_get(event.delta, "container")
                if container:
                    usage["sandbox_container_id"] = _safe_get(container, "id")

                # Include web search sources in usage data
                sources = web_search_extractor.get_sources()
                if sources:
                    usage["web_search_sources"] = sources

                if usage:
                    yield LLMStreamEvent.usage_frame(usage)

        # Provider tool calls that never made it into a usage frame
        if provider_tool_calls and not provider_tool_calls_yielded:
            final_data = {"provider_tool_calls": merged_provider_tool_calls()}
            sources = web_search_extractor.get_sources()
            if sources:
                final_data["web_search_sources"] = sources
            yield LLMStreamEvent.usage_frame(final_data)


class GeminiStreamProcessor:
    """Gemini-specific stream processing."""

    @staticmethod
    async def process_stream(response) -> AsyncGenerator[LLMStreamEvent, None]:
        """
        Process Gemini content stream.

        Uses async iteration for true real-time streaming - chunks are
        yielded as they arrive from the API, not buffered. Extracts web
        search sources from grounding metadata when Google Search is enabled.

        Tool-call lifecycle: Gemini delivers function calls whole, so START
        and READY fire back-to-back. Gemini assigns no call ids — the id is
        left empty and synthesized downstream by the tool loop.

        Args:
            response: Gemini async content stream

        Yields:
            LLMStreamEvent
        """
        usage_extractor = GeminiUsageExtractor()
        web_search_extractor = GeminiWebSearchExtractor()
        url_context_results = {}
        hosted_tool_ran = False
        wrote_text = False
        hit_token_limit = False

        # Use async for to properly iterate over async stream
        async for chunk in response:
            # Handle candidates (both text and function calls)
            if hasattr(chunk, "candidates") and chunk.candidates:
                for candidate in chunk.candidates:
                    finish_reason = getattr(candidate, "finish_reason", None)
                    if getattr(finish_reason, "value", finish_reason) == "MAX_TOKENS":
                        hit_token_limit = True
                    if hasattr(candidate, "content") and candidate.content:
                        for part in candidate.content.parts or []:
                            if getattr(part, "tool_call", None):
                                hosted_tool_ran = True
                            # Handle text parts
                            if hasattr(part, "text") and part.text:
                                if getattr(part, "thought", False):
                                    yield LLMStreamEvent.thinking_delta(part.text)
                                else:
                                    wrote_text = True
                                    yield LLMStreamEvent.text_delta(part.text)

                            # Handle function calls (Gemini's tool calling).
                            # Arguments travel only via TOOL_CALL_READY — a
                            # `content` arg is tool input, never chat text.
                            if hasattr(part, "function_call") and part.function_call:
                                fc = part.function_call

                                arguments = (
                                    json.dumps(dict(fc.args)) if fc.args else "{}"
                                )
                                # Gemini 3.x signs each function call; the
                                # signature must be echoed when the call is
                                # replayed or the next round is rejected.
                                signature = getattr(part, "thought_signature", None)
                                yield LLMStreamEvent.tool_call_start("", fc.name)
                                yield LLMStreamEvent.tool_call_ready(
                                    ToolCallRequest(
                                        id="",  # Gemini doesn't provide IDs
                                        name=fc.name,
                                        arguments=arguments,
                                        thought_signature=(
                                            base64.b64encode(signature).decode()
                                            if signature
                                            else None
                                        ),
                                    )
                                )

                    for result in _extract_gemini_url_metadata(candidate):
                        key = result.get("url") or json.dumps(result, sort_keys=True)
                        url_context_results[key] = result

            # Extract web search sources from grounding metadata (usually in final chunk)
            web_search_extractor.process_chunk(chunk)

            # Update usage metadata
            usage_extractor.update_from_chunk(chunk)
            provisional = usage_extractor.provisional_usage()
            if provisional:
                yield LLMStreamEvent.usage_frame(provisional)

        if hit_token_limit:
            yield _out_of_tokens_event(wrote_text)

        # Yield final usage frame with provider tool calls and web search sources
        usage = usage_extractor.get_final_usage() or {}
        if url_context_results:
            usage["provider_tool_calls"] = _build_gemini_url_context_tool_calls(
                list(url_context_results.values())
            )

        if hosted_tool_ran:
            usage["hosted_tool_ran"] = True

        # Include web search sources in usage data
        sources = web_search_extractor.get_sources()
        if sources:
            usage["web_search_sources"] = sources

        if usage:
            yield LLMStreamEvent.usage_frame(usage)


class StreamAggregator:
    """Utility for aggregating streaming responses into complete text."""

    @staticmethod
    async def aggregate_stream(stream: AsyncGenerator[LLMStreamEvent, None]) -> str:
        """
        Aggregate all text deltas from an event stream into a single string.

        Args:
            stream: Async generator yielding LLMStreamEvent

        Returns:
            Complete aggregated text
        """
        response_text = ""
        async for event in stream:
            if event.kind is StreamEventKind.TEXT_DELTA:
                response_text += event.text
        return response_text
