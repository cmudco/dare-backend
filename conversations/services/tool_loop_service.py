"""
Tool Loop Service.

The bounded multi-round tool loop at the heart of an LLM turn:

    stream model → collect tool calls → execute → append native tool turns
    → stream again … until the model answers in text or the round cap hits.

Replaces the old hardcoded two-step flow (one tool round, then one
synthesis call with tools stripped and results flattened into a prose user
message). Here the model keeps its tools across rounds, sees results as
provider-native ``role:"tool"`` turns, and can chain calls — search, read,
search again, then chart. Once the ``ToolLoopConfig`` bounds are reached
(``MAX_TOOL_ROUNDS`` by default) the next call keeps the same tools but
forbids calling them, forcing a final text answer, so termination is
guaranteed. The tools stay in the request because providers bind a turn's
earlier output to them: withdrawing them mid-turn made Claude answer with
nothing and Gemini call a tool anyway. A short note tells the model the
budget is spent, since one stopped mid-task otherwise ends its turn silently.

Text accumulates ACROSS rounds (post-tool text appends after a paragraph
break instead of replacing what the user already read), usage accumulates
across rounds for billing, and every tool-call lifecycle moment streams to
the FE through the unified ``ToolEventEmitter`` vocabulary.

The loop is host-agnostic: everything turn-specific — persistence, chunk
formatting, billing — reaches it through a ``ToolLoopBinding`` (chat's is
``ChatToolLoopBinding``; workflows bring their own over ``WorkflowRunStep``).
"""

import asyncio
import logging
import os
from collections import deque
from dataclasses import dataclass, field, replace
from itertools import count
from typing import Any, Dict, List, Optional

from django.utils.translation import gettext_lazy as _

from artifacts.constants import CHANGE, MAKE
from conversations.constants import MAX_TOOL_ROUNDS, ProviderTool
from conversations.services.message_helpers.usage_helpers import (
    UsageAccumulator,
    estimate_usage,
)
from conversations.services.next_step import take_next_step
from conversations.services.tool_execution_service import (
    ToolExecutionContext,
    ToolExecutionService,
    refusal_of,
    tool_execution_service,
)
from core.services.code_sandbox import SANDBOX_TOOL_TYPE, SandboxFile
from core.services.dtos import (
    LLMQueryRequest,
    StreamEventKind,
    ToolCallRequest,
    ToolLoopConfig,
)
from core.services.llm_helpers.standard_message_helpers import with_system_note
from core.services.llm_helpers.tool_turn_helpers import (
    build_assistant_tool_call_turn,
    build_tool_budget_spent_turn,
    build_tool_result_turn,
    synthesize_tool_call_id,
)
from core.services.provider_tool_requests import (
    REQUESTED_TOOLS,
    build_tool_release_turn,
    released_tools,
)
from core.services.tool_loop.binding import ToolLoopBinding
from core.services.tool_loop.events import ToolEventEmitter
from core.services.tool_loop.tool import tool_name
from dare_tools.services.retrieval_tool_executor import RetrievalScope

logger = logging.getLogger(__name__)

# Usage keys that show the provider ran a tool of its own during a round.
HOSTED_TOOL_SIGNS = ("hosted_tool_ran", "web_search_sources", "provider_tool_calls")


def _cancel_requested() -> bool:
    task = asyncio.current_task()
    return bool(task and task.cancelling())


@dataclass
class ToolLoopResult:
    """Outcome of a full tool-loop turn.

    ``token_usage`` carries the summed token totals plus the extras the
    finalization helpers read (``web_search_sources``,
    ``provider_tool_calls``, ``sandbox_files``, ``memory_context``) — the
    same dict shape the single-call flow produced, so finalization is
    unchanged.
    """

    text: str = ""
    token_usage: Optional[Dict[str, Any]] = None
    usage_breakdown: List[Dict[str, Any]] = field(default_factory=list)
    rounds_used: int = 0
    tool_calls_made: int = 0
    interrupted: bool = False
    # The stream stalled or broke; ``stream_error`` says how.
    timed_out: bool = False
    stream_error: Optional[Exception] = None
    cancelled: bool = False
    error_response: Optional[Dict[str, Any]] = None
    # What the provider said when it failed, or that the reply was cut short; ``text``
    # ends with it too.
    provider_failure: Optional[str] = None
    rounds_capped: bool = False


EMPTY_REPLY_NOTE = (
    "Important: return a substantive answer. Do not end the turn with empty content. "
    "If the request is ambiguous, state your interpretation and answer it directly."
)
# The reply of a model that made something and had nothing to add. It needs some text:
# an empty reply counts as one that died, and no provider takes one back as history.
ONLY_WHAT_WAS_MADE = _("Here is what I made.")
# Ends a reply that its token limit cut short.
OUT_OF_TOKENS_NOTE = _(
    "_The response stopped because the model ran out of output tokens. "
    "Raise Max Tokens in this chat's settings and try again._"
)
OUT_OF_TOKENS_REASON = _(
    "The model ran out of output tokens: the reply reached this chat's Max Tokens."
)


class ToolLoopService:
    """Runs the bounded tool loop for one host turn."""

    def __init__(
        self,
        llm_service,
        config: ToolLoopConfig = ToolLoopConfig(max_rounds=MAX_TOOL_ROUNDS),
    ) -> None:
        self.llm_service = llm_service
        self.config = config
        self.execution_service: ToolExecutionService = tool_execution_service
        # Providers send nothing while a model writes a long tool argument (a
        # whole document) or reasons; a 24k-character document took 75s.
        self.stream_idle_timeout_seconds = float(
            os.environ.get("LLM_STREAM_IDLE_TIMEOUT_SECONDS", "120")
        )
        # The provider sends nothing while sandbox code runs or files upload.
        self.sandbox_idle_timeout_seconds = float(
            os.environ.get("LLM_SANDBOX_IDLE_TIMEOUT_SECONDS", "300")
        )

    async def _stream_round(self, prepared, messages, tools, allow_tool_calls=True):
        """Yield provider events, failing when a stream goes silent.

        The timeout resets after every event, so healthy long responses are
        unaffected. It specifically bounds the no-first-token / stalled-stream
        case that otherwise leaves an empty assistant placeholder forever.
        """
        iterator = self.llm_service.stream_round(
            prepared, messages, tools, allow_tool_calls=allow_tool_calls
        ).__aiter__()
        idle_timeout = (
            self.sandbox_idle_timeout_seconds
            if ProviderTool.CODE_SANDBOX in released_tools(messages)
            or any(tool.get("type") == SANDBOX_TOOL_TYPE for tool in tools or [])
            else self.stream_idle_timeout_seconds
        )
        while True:
            try:
                event = await asyncio.wait_for(anext(iterator), timeout=idle_timeout)
            except StopAsyncIteration:
                # The HTTP client stack can absorb a task cancellation while
                # closing the response and report a clean end of stream
                # instead; the task's pending-cancel flag is the reliable tell.
                if _cancel_requested():
                    raise asyncio.CancelledError()
                return
            except TimeoutError as exc:
                await iterator.aclose()
                raise TimeoutError(
                    f"The model stream was idle for {idle_timeout:g} seconds"
                ) from exc
            if _cancel_requested():
                await iterator.aclose()
                raise asyncio.CancelledError()
            yield event

    async def run(
        self,
        request: LLMQueryRequest,
        binding: ToolLoopBinding,
        retrieval_scope: Optional[RetrievalScope],
        regenerate: bool = False,
        messages: Optional[List[Dict[str, Any]]] = None,
    ) -> ToolLoopResult:
        """Run the loop and return the finished turn.

        Args:
            request: Built LLMQueryRequest for the turn.
            binding: Host binding — persistence, stream sink, billing gate,
                event correlation (chat message or workflow step).
            retrieval_scope: Attached-source scope for search_documents.
            regenerate: True when regenerating — clears the turn's prior
                tool-call rows so history and the FE never show ghosts.
            messages: Host-built prompt replacing the chat prompt build.
        """
        turn_key = binding.store.turn_key
        if regenerate:
            await binding.store.clear_prior_tool_calls()

        try:
            prepared = await self.llm_service.prepare_chat(request, messages)
            messages = list(prepared.messages)
            if note := await binding.policy.opening_note(prepared.tools or []):
                messages = with_system_note(messages, note)
            prompt = await asyncio.to_thread(
                estimate_usage, messages, prepared.tools, ""
            )
            allowed, refusal = await binding.gate.expect(prompt["input_tokens"])
        except asyncio.CancelledError:
            logger.info("[journey] mid=%s cancelled during prepare", turn_key)
            return ToolLoopResult(cancelled=True)
        if not allowed:
            return ToolLoopResult(interrupted=True, error_response=refusal)
        logger.info(
            "[journey] mid=%s prepared: %d prompt turns, %d tools, regenerate=%s",
            turn_key,
            len(messages),
            len(prepared.tools or []),
            regenerate,
        )
        emitter = ToolEventEmitter(binding.send_callback, binding.correlation)
        if prepared.context_trace:
            # Persist first, then emit: a client that misses the event (or
            # refreshes) still gets the trace from the turn's payload. An empty
            # trace is kept too: it records that the prompt carried no sources.
            await binding.store.save_context_trace(prepared.context_trace)
            await emitter.context_trace(prepared.context_trace)
        usage = UsageAccumulator(prepared.ai_service.billing_mode)
        ctx = ToolExecutionContext(
            message=binding.message,
            conversation=binding.conversation,
            user=binding.user,
            send_callback=binding.send_callback,
            emitter=emitter,
            store=binding.store,
            retrieval_scope=retrieval_scope,
            artifact_host=binding.artifact_host,
            policy=binding.policy,
            offered_tools=frozenset(map(tool_name, prepared.tools or [])),
        )

        result = ToolLoopResult()
        text_accum = ""
        thinking_accum = ""
        web_search_sources: List[Dict] = []
        provider_tool_calls: List[Dict] = []
        sandbox_files: List[SandboxFile] = []
        sent_provider_ids: set = set()
        empty_stream_retried = False

        # One extra stream attempt is reserved for the initial empty-response
        # recovery. ``round_index`` remains the logical tool round, so a
        # provider anomaly cannot consume the user's bounded tool budget.
        tools_open = True
        hosted_tool_ran = False
        called: List[str] = []
        made_something = False
        cut_short = False
        notes_due: List[Dict[str, Any]] = []
        held_tools = dict(prepared.held_tools)
        for stream_index in range(1, self.config.max_rounds + 3):
            round_index = stream_index - int(empty_stream_retried)
            if round_index > self.config.max_rounds + 1:
                break
            result.rounds_used = round_index
            tools = prepared.tools
            pending_calls: List[ToolCallRequest] = []
            synthesized_ids: deque = deque()
            positions = count()
            round_has_text = False
            round_text = ""
            round_has_thinking = False
            round_thinking = ""
            round_thinking_blocks: List[Dict[str, str]] = []
            round_provider_content: Dict[int, Dict[str, Any]] = {}
            round_stop_reason = None
            round_cut = False
            server_call_waits = False
            logger.info(
                "[journey] mid=%s round %d start (tools=%s)",
                turn_key,
                round_index,
                "on" if tools and tools_open else "off",
            )

            try:
                async for event in self._stream_round(
                    prepared, messages, tools, allow_tool_calls=tools_open
                ):
                    if event.kind is StreamEventKind.TEXT_DELTA:
                        if not event.text:
                            continue
                        if not round_has_text and text_accum:
                            # New segment after a tool round: append, never replace.
                            text_accum += "\n\n"
                        round_has_text = True
                        round_text += event.text
                        text_accum += event.text
                        if event.failure:
                            result.provider_failure = event.failure
                        await binding.sink.text(text_accum)

                    elif event.kind is StreamEventKind.THINKING_DELTA:
                        if not event.text:
                            continue
                        if not round_has_thinking and thinking_accum:
                            thinking_accum += "\n\n"
                        round_has_thinking = True
                        round_thinking += event.text
                        thinking_accum += event.text
                        await binding.sink.thinking(text_accum, thinking_accum)

                    elif event.kind is StreamEventKind.THINKING_BLOCK_READY:
                        if event.provider_thinking_block:
                            round_thinking_blocks.append(event.provider_thinking_block)

                    elif (
                        event.kind is StreamEventKind.PROVIDER_CONTENT_BLOCK_READY
                        and event.provider_content_block is not None
                        and event.provider_block_index is not None
                    ):
                        round_provider_content[event.provider_block_index] = (
                            event.provider_content_block
                        )

                    elif event.kind is StreamEventKind.TOOL_CALL_START:
                        call_id = event.tool_call_id
                        if not call_id:
                            # Providers without call ids (Gemini): synthesize one
                            # and hand it to the matching READY via FIFO order.
                            call_id = synthesize_tool_call_id(
                                turn_key, round_index, next(positions)
                            )
                            synthesized_ids.append(call_id)
                        origin, server_slug, _ = ToolExecutionService._classify(
                            event.tool_name or ""
                        )
                        await emitter.tool_call_pending(
                            call_id,
                            event.tool_name or "",
                            server_slug,
                            origin,
                            round_index,
                        )

                    elif event.kind is StreamEventKind.TOOL_CALL_ARGS_DELTA:
                        progress_id = event.tool_call_id or (
                            synthesized_ids[-1] if synthesized_ids else ""
                        )
                        if progress_id:
                            await emitter.args_progress(progress_id, event.args_len)

                    elif (
                        event.kind is StreamEventKind.TOOL_CALL_READY
                        and event.tool_call
                    ):
                        call = event.tool_call
                        if not call.id:
                            call = call.with_id(
                                synthesized_ids.popleft()
                                if synthesized_ids
                                else synthesize_tool_call_id(
                                    turn_key, round_index, next(positions)
                                )
                            )
                        pending_calls.append(call)

                    elif event.kind is StreamEventKind.OUT_OF_TOKENS:
                        round_cut = True

                    elif event.kind is StreamEventKind.USAGE and event.usage:
                        observed_usage = dict(event.usage)
                        if observed_usage.get("provisional"):
                            # Interim counts only matter if the turn is
                            # stopped; the final frame replaces them.
                            usage.observe(round_index, observed_usage)
                            continue
                        if round_thinking:
                            observed_usage["thinking_summary"] = round_thinking
                        round_stop_reason = (
                            observed_usage.get("stop_reason") or round_stop_reason
                        )
                        server_call_waits = bool(
                            observed_usage.pop("waiting_server_calls", None)
                        )
                        usage.observe(round_index, observed_usage)
                        hosted_tool_ran = hosted_tool_ran or any(
                            event.usage.get(key) for key in HOSTED_TOOL_SIGNS
                        )
                        if event.usage.get("web_search_sources"):
                            web_search_sources = event.usage["web_search_sources"]
                        sandbox_files.extend(event.usage.get("sandbox_files") or [])
                        for provider_call in (
                            event.usage.get("provider_tool_calls") or []
                        ):
                            await self._emit_provider_tool_call(
                                emitter, provider_call, round_index, sent_provider_ids
                            )
                            provider_tool_calls.append(provider_call)

                        can_continue, error_response = await binding.gate.check(
                            usage.totals()
                        )
                        if not can_continue:
                            result.interrupted = True
                            result.error_response = error_response
                            break

            except Exception as exc:
                # Return the partial turn instead of raising: text the user
                # already read, usage still to be charged, and tool work already
                # persisted must survive a stalled or broken provider stream.
                is_stall = isinstance(exc, TimeoutError)
                result.timed_out = True
                result.stream_error = exc
                if round_text or round_thinking:
                    # It was written, so the provider bills it, reported or not.
                    usage.observe(
                        round_index,
                        {
                            **estimate_usage(
                                messages,
                                tools,
                                round_text + round_thinking,
                                observed=usage.round_usage(round_index),
                            ),
                            "stop_reason": "stream failed",
                        },
                    )
                # Error-level logging creates a Sentry event even though the
                # failure is handled so partial output can be preserved.
                logger.error(
                    "[ToolLoopService] %s (round %s, turn %s) — "
                    "finishing with the partial turn",
                    exc,
                    round_index,
                    turn_key,
                    exc_info=not is_stall,
                    extra={
                        "stream_failure": "timeout" if is_stall else "exception",
                        "model": prepared.llm.identifier,
                        "provider": prepared.llm.provider,
                        "turn_id": turn_key,
                        "round_index": round_index,
                        "idle_timeout_seconds": self.stream_idle_timeout_seconds,
                        "has_partial_text": bool(text_accum),
                    },
                )
                break
            except asyncio.CancelledError:
                # The user pressed stop. The provider generator has already
                # unwound at its await, closing the HTTP stream. Return the
                # partial turn so the host can persist what was streamed.
                result.cancelled = True
                usage.observe(
                    round_index,
                    estimate_usage(
                        messages,
                        tools,
                        round_text + round_thinking,
                        observed=usage.round_usage(round_index),
                    ),
                )
                logger.info(
                    "[journey] mid=%s cancelled mid-stream (round %d)",
                    turn_key,
                    round_index,
                )
                break

            logger.info(
                "[journey] mid=%s round %d stream done: text=%d chars, "
                "pending_calls=%s, interrupted=%s",
                turn_key,
                round_index,
                len(text_accum),
                [call.name for call in pending_calls],
                result.interrupted,
            )
            if result.interrupted:
                break
            if round_cut and pending_calls:
                pending_calls[-1] = replace(pending_calls[-1], cut_off=True)
            if pending_calls and not tools_open:
                # The budget is spent; a call made anyway is not run.
                logger.warning(
                    "[journey] mid=%s ignored %d tool call(s) made after the cap",
                    turn_key,
                    len(pending_calls),
                )
                pending_calls = []
            # Silence changes nothing: the turn still ends where it was cut off.
            if round_cut or round_text.strip() or pending_calls:
                cut_short = round_cut
            if (
                not pending_calls
                and round_stop_reason == "pause_turn"
                and round_provider_content
            ):
                # Anthropic paused a long server-tool turn (e.g. many sandbox
                # runs); echoing its content back lets the model carry on.
                messages.append(
                    build_assistant_tool_call_turn(
                        round_text,
                        [],
                        provider_assistant_content=[
                            round_provider_content[index]
                            for index in sorted(round_provider_content)
                        ],
                    )
                )
                continue
            if not pending_calls:
                if made_something and not text_accum.strip():
                    text_accum += str(ONLY_WHAT_WAS_MADE)
                if cut_short:
                    text_accum += "\n\n" if text_accum else ""
                    text_accum += str(OUT_OF_TOKENS_NOTE)
                    result.provider_failure = str(OUT_OF_TOKENS_REASON)
                elif not text_accum and not empty_stream_retried:
                    # Anthropic can occasionally close a successful HTTP 200
                    # stream with usage but no content block. Retry once with
                    # the same turn and a note; this is safe because no text was
                    # emitted and the round called no tool.
                    empty_stream_retried = True
                    logger.warning(
                        "[ToolLoopService] Provider returned an empty stream; "
                        "retrying the round once with explicit answer guidance."
                    )
                    messages = [dict(message) for message in messages]
                    if messages and messages[-1].get("role") == "user":
                        prior_content = messages[-1].get("content") or ""
                        messages[-1]["content"] = (
                            [*prior_content, {"type": "text", "text": EMPTY_REPLY_NOTE}]
                            if isinstance(prior_content, list)
                            else f"{prior_content}\n\n{EMPTY_REPLY_NOTE}"
                        )
                    else:
                        messages.append({"role": "user", "content": EMPTY_REPLY_NOTE})
                    continue
                break  # The turn is done.

            messages.append(
                build_assistant_tool_call_turn(
                    round_text,
                    pending_calls,
                    provider_thinking_blocks=round_thinking_blocks,
                    provider_assistant_content=[
                        round_provider_content[index]
                        for index in sorted(round_provider_content)
                    ],
                )
            )
            # After the last round there is no other in which to use a released tool.
            if round_index == self.config.max_rounds:
                held_tools = {}
            # A next step named before a tool runs is not shown, so it takes no place.
            shown_text, _step = take_next_step(text_accum)
            try:
                tool_results = await self.execution_service.execute_round(
                    pending_calls,
                    replace(
                        ctx,
                        position=len(shown_text),
                        after_hosted_tool=hosted_tool_ran,
                        earlier_calls=tuple(called),
                        held_tools=held_tools,
                    ),
                    round_index,
                )
            except asyncio.CancelledError:
                result.cancelled = True
                logger.info(
                    "[journey] mid=%s cancelled during tool execution (round %d)",
                    turn_key,
                    round_index,
                )
                break
            messages.extend(
                build_tool_result_turn(tool_result) for tool_result in tool_results
            )
            # What could not run is no action either, so the model may try again.
            called += [
                call.name
                for call in pending_calls
                if not refusal_of(call, ctx.offered_tools)
            ]
            result.tool_calls_made = len(called)
            # The latest attempt decides: after one that failed, silence is no answer.
            for tool_result in tool_results:
                if tool_result.made or tool_result.tool_name in (MAKE, CHANGE):
                    made_something = tool_result.made
            allowed = {
                REQUESTED_TOOLS.get(tool_result.tool_name)
                for tool_result in tool_results
                if not tool_result.is_error
            }
            released = {
                tool: held.definition
                for tool, held in held_tools.items()
                if tool in allowed
            }

            budget_spent = (
                self.config.max_tool_calls is not None
                and result.tool_calls_made >= self.config.max_tool_calls
            )
            if round_index == self.config.max_rounds or budget_spent:
                tools_open = False
                result.rounds_capped = True
                spent_turn = build_tool_budget_spent_turn()
                if limit_note := await binding.policy.limit_note():
                    spent_turn["content"] += f"\n\n{limit_note}"
                notes_due.append(spent_turn)
                logger.info(
                    "[journey] mid=%s tool cap hit (round %d, %d calls) — next "
                    "round forces a text answer",
                    turn_key,
                    round_index,
                    result.tool_calls_made,
                )
                await emitter.rounds_capped(round_index)
            elif released:
                notes_due.append(build_tool_release_turn(released))
                held_tools = {
                    tool: held
                    for tool, held in held_tools.items()
                    if tool not in released
                }
            elif stop_note := await binding.policy.stop_note(called, hosted_tool_ran):
                tools_open = False
                notes_due.append({"role": "user", "content": stop_note})
            # Claude runs a call to its own tool that it made beside ours only when
            # it gets the results and nothing else; any note waits a round.
            if not server_call_waits:
                messages.extend(notes_due)
                notes_due = []

        token_usage = usage.totals() if usage.has_usage() else {}
        if web_search_sources:
            token_usage["web_search_sources"] = web_search_sources
        if provider_tool_calls:
            token_usage["provider_tool_calls"] = provider_tool_calls
        if sandbox_files:
            token_usage["sandbox_files"] = sandbox_files
        if prepared.memory_context:
            token_usage["memory_context"] = prepared.memory_context

        result.text = text_accum
        result.token_usage = token_usage or None
        logger.info(
            "[journey] mid=%s loop done: rounds=%d, tool_calls=%d, "
            "text=%d chars, tokens=%s/%s, interrupted=%s, timed_out=%s, "
            "cancelled=%s",
            turn_key,
            result.rounds_used,
            result.tool_calls_made,
            len(text_accum),
            (token_usage or {}).get("input_tokens"),
            (token_usage or {}).get("output_tokens"),
            result.interrupted,
            result.timed_out,
            result.cancelled,
        )
        result.usage_breakdown = usage.breakdown()
        return result

    # ========== Helpers ==========

    @staticmethod
    async def _emit_provider_tool_call(
        emitter: ToolEventEmitter,
        provider_call: Dict[str, Any],
        round_index: int,
        sent_ids: set,
    ) -> None:
        """Emit a provider-executed tool (web fetch, url context) as a result event."""
        call_id = provider_call.get("id") or ""
        if not call_id or call_id in sent_ids:
            return
        sent_ids.add(call_id)
        await emitter.tool_call_result(
            call_id,
            provider_call.get("name", ""),
            provider_call.get("provider", "provider"),
            "provider",
            round_index,
            status=provider_call.get("status", "completed"),
            result=provider_call.get("result"),
        )
