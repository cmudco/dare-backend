"""
Tool-turn message builders (OpenAI wire format).

The internal message schema for tool use is OpenAI's: an assistant turn
carrying ``tool_calls`` followed by one ``role:"tool"`` turn per result.
OpenAI-compatible providers (including the LiteLLM wallet proxy, which
fronts every provider) consume these turns verbatim; Claude and Gemini get
them translated at the provider edge by
``core.services.llm_utils.provider_message_converters``.
"""

import json
import logging
from copy import deepcopy
from types import MappingProxyType
from typing import Any, Dict, List, Mapping, Optional, Sequence

from artifacts.constants import USE_SKILL
from conversations.constants import (
    OPEN_TOOL_CALLS,
    SEARCH_TOOL_RESULTS,
    TOOL_RESULT_HISTORY_MAX_CHARS,
    UNSEARCHED_TOOLS,
    ToolCallStatus,
)
from core.services.dtos.tool_dto import ToolCallRequest, ToolCallResult
from skills.services.library import get_skill, has_skill

from .things_made import saved_version

logger = logging.getLogger(__name__)

# Only titles/URLs are persisted for hosted search; without saying so, a
# later turn reads the bare list as "the search returned no content" and
# disowns quotes the original answer took from the pages.
WEB_SEARCH_HISTORY_NOTE = (
    "Search results (titles, URLs and quoted passages only. The page text was available when "
    "the answer was written but is not kept in history):"
)

# Sent when a turn runs out of tool calls, and replayed with that turn in
# history: a model stopped mid-task otherwise ends its turn silently, and a
# later turn that cannot see the limit disowns the answer that mentioned it.
# It says when the limit ends, or a later turn takes it as still in force.
TOOL_BUDGET_SPENT_NOTE = (
    "[Automatic note, not from the user] The tool limit for this reply has been "
    "reached, so no more tool calls will run before the user's next message. "
    "Answer the user now from the results above, and say plainly if any part of "
    "the request is not done. Their next message starts a fresh limit: if they "
    "ask you to carry on, call the tools you still need."
)


def synthesize_tool_call_id(message_id: Any, round_index: int, position: int) -> str:
    """Deterministic id for providers that assign none (Gemini)."""
    return f"tc-{message_id}-r{round_index}-{position}"


def build_assistant_tool_call_turn(
    text: str,
    tool_calls: Sequence[ToolCallRequest],
    provider_thinking_blocks: Sequence[Dict[str, str]] = (),
    provider_assistant_content: Sequence[Dict[str, Any]] = (),
) -> Dict[str, Any]:
    """Assistant turn announcing the calls the model made this round.

    Gemini's ``thought_signature`` rides along on the call entry when
    present; the Gemini converter reattaches it to the function_call part
    (Gemini 3.x rejects replays without it). Same-turn rounds always run
    on the provider that produced the call, so other providers never see
    the extra key.
    """
    entries = []
    for call in tool_calls:
        entry = {
            "id": call.id,
            "type": "function",
            "function": {
                "name": call.name,
                # Providers take back an object only. For a call that broke off, its
                # result says that this is not what the model wrote.
                "arguments": call.arguments if call.parsed_arguments else "{}",
            },
        }
        if getattr(call, "thought_signature", None):
            entry["thought_signature"] = call.thought_signature
        entries.append(entry)
    turn = {
        "role": "assistant",
        "content": text or "",
        "tool_calls": entries,
    }
    if provider_thinking_blocks:
        turn["provider_thinking_blocks"] = list(provider_thinking_blocks)
    if provider_assistant_content:
        # This is the provider's complete assistant response in original block
        # order. It is deliberately kept separate from our normalized schema:
        # Claude requires this message to be echoed unchanged when tool results
        # continue a response containing signed thinking blocks.
        turn["provider_assistant_content"] = deepcopy(list(provider_assistant_content))
    return turn


def build_tool_result_turn(result: ToolCallResult) -> Dict[str, Any]:
    """``role:"tool"`` turn carrying one call's outcome back to the model.

    ``content`` is already model-facing text (failures arrive as
    ``"Error: ..."`` from the executor formatting), so no shaping happens
    here. ``name`` is kept because the Gemini converter needs it to build a
    ``function_response`` part.
    """
    return {
        "role": "tool",
        "tool_call_id": result.tool_call_id,
        "name": result.tool_name,
        "content": result.content,
    }


def build_tool_budget_spent_turn() -> Dict[str, Any]:
    """Turn telling the model its tool calls for this turn are used up."""
    return {"role": "user", "content": TOOL_BUDGET_SPENT_NOTE}


def build_history_tool_turns(
    message_id: Any,
    tool_call_rows: List[Any],
    web_quotes: str = "",
    sources: Mapping[Optional[int], str] = MappingProxyType({}),
) -> List[Dict[str, Any]]:
    """Reconstruct structured tool turns from persisted ``MessageToolCall`` rows.

    Rows are grouped by ``round_index`` (legacy rows with 0 form one group)
    and each group becomes an assistant-with-tool_calls turn followed by its
    ``role:"tool"`` result turns — the exact sequence the model originally
    produced, so Claude's tool_use/tool_result adjacency constraint holds on
    replay.

    Args:
        message_id: Id of the owning message (used to synthesize missing
            call ids deterministically).
        tool_call_rows: MessageToolCall rows in created order.
        sources: What the calls that made something wrote, by the version they saved.

    Returns:
        Flat list of message dicts in internal (OpenAI) format.
    """
    rounds: Dict[int, List[Any]] = {}
    for row in tool_call_rows:
        rounds.setdefault(row.round_index, []).append(row)

    turns: List[Dict[str, Any]] = []
    for round_index in sorted(rounds):
        rows = rounds[round_index]
        requests = []
        results = []
        for position, row in enumerate(rows):
            call_id = row.tool_call_id or synthesize_tool_call_id(
                message_id, round_index, position
            )
            arguments = row.arguments
            source = sources.get(saved_version(row))
            if source is not None:
                arguments = {**arguments, "source": source}
            arguments = (
                json.dumps(arguments, ensure_ascii=False)
                if isinstance(arguments, (dict, list))
                else str(arguments or "{}")
            )
            requests.append(
                ToolCallRequest(id=call_id, name=row.tool_name, arguments=arguments)
            )
            results.append(
                ToolCallResult(
                    tool_call_id=call_id,
                    tool_name=row.tool_name,
                    origin=row.origin,
                    server_slug=row.server_slug,
                    content=_history_result_text(row, call_id, web_quotes),
                )
            )
        turns.append(build_assistant_tool_call_turn("", requests))
        turns.extend(build_tool_result_turn(result) for result in results)

    return turns


def summarize_tool_usage(tool_call_rows: List[Any]) -> str:
    """One-line usage note for messages outside the full-replay window; empty
    when no call ran."""
    counts: Dict[str, int] = {}
    for row in tool_call_rows:
        if row.status == ToolCallStatus.CANCELLED:
            continue
        counts[row.tool_name] = counts.get(row.tool_name, 0) + 1
    if not counts:
        return ""
    parts = [
        name if count == 1 else f"{name} x{count}"
        for name, count in sorted(counts.items())
    ]
    return f"[used tools: {', '.join(parts)}]"


def has_stored_web_search_results(tool_call_rows: List[Any]) -> bool:
    """True when any provider web_search row carries its persisted results."""
    return any(
        row.tool_name == "web_search" and not _is_unstored_web_search(row)
        for row in tool_call_rows
    )


def _is_unstored_web_search(row: Any) -> bool:
    # Rows saved before results were captured hold a bare "{}".
    return row.tool_name == "web_search" and (row.result or "").strip() in (
        "",
        "{}",
        "null",
    )


def _history_result_text(row: Any, call_id: str, web_quotes: str = "") -> str:
    """Model-facing result text for a persisted tool call, truncated.

    Never returns an empty string: an empty ``role:"tool"`` turn risks being
    dropped by empty-content message filters, which orphans its parent
    assistant ``tool_calls`` turn and makes providers reject the whole
    request (tool_use without a matching tool_result).
    """
    if row.status == ToolCallStatus.CANCELLED:
        return f"Not run. DARE told the user: {row.error}"
    if row.status in OPEN_TOOL_CALLS:
        return "(No result yet: this call has not finished.)"
    if row.status == "failed" or (not row.result and row.error):
        return f"Error: {row.error or 'tool execution failed'}"
    if _is_unstored_web_search(row):
        return (
            "(Search results for this call were not stored. This does not "
            "mean the search returned nothing.)"
        )
    if row.tool_name == USE_SKILL and has_skill(row.arguments["name"]):
        # What is made later in the chat follows the same instructions.
        return get_skill(row.arguments["name"]).text
    if (row.model_text_chars or 0) > TOOL_RESULT_HISTORY_MAX_CHARS:
        # Never a cut-off excerpt: seeing one, models retract the sound answer
        # they gave when they had the full text.
        how_to_see_it = (
            "Call the tool again if you need it"
            if row.tool_name in UNSEARCHED_TOOLS
            else f"{SEARCH_TOOL_RESULTS}, when offered, finds any part of it; "
            f"tool_call_id: {call_id}"
        )
        return (
            f"[Full text, {row.model_text_chars} characters, was in the prompt for "
            "this turn. Tool results this long are dropped from history after "
            "their turn, so later turns see only this note; your answer on this "
            "turn was grounded in that text. "
            f"{how_to_see_it}]"
        )
    text = row.model_text_start or row.result or ""
    if row.tool_name == "web_search":
        # Quotes go first so truncation of the result list never drops them.
        text = f"{WEB_SEARCH_HISTORY_NOTE}\n{web_quotes}{text}"
    if not text.strip():
        return "(tool completed with no output)"
    if len(text) > TOOL_RESULT_HISTORY_MAX_CHARS:
        text = (
            text[:TOOL_RESULT_HISTORY_MAX_CHARS]
            + f"\n... [truncated, {len(text)} total chars]"
        )
    return text
