"""
Conversation-history builders for LLM context.

Rebuilds prior turns in the internal (OpenAI) message format. Assistant
messages that used tools replay as structured tool turns — the
assistant-with-``tool_calls`` turn followed by its ``role:"tool"`` results —
reconstructed from persisted ``MessageToolCall`` rows, instead of the old
"--- Tool Results ---" prose.

What an older turn says changes in two cases only. The calls of old replies compress
to a one-line usage note (``TOOL_HISTORY_MESSAGE_WINDOW``), and the source of a thing
leaves when the thing changes (``things_made``).
"""

import logging
from typing import Any, Dict, List, Optional

from channels.db import database_sync_to_async
from django.db.models import Prefetch
from django.db.models.functions import Left, Length

from artifacts.constants import MAKE
from conversations.constants import (
    DARE_NOTE_END,
    DARE_NOTE_START,
    MAX_TOOL_ROUNDS,
    TOOL_RESULT_HISTORY_MAX_CHARS,
    SenderType,
)
from conversations.models import Conversation, Message, MessageToolCall
from core.services.provider_tool_requests import REQUESTED_TOOLS

from .db_helpers import convert_file_to_base64_dict
from .things_made import NOTE_TAG, ThingsMade
from .tool_turn_helpers import (
    build_history_tool_turns,
    build_tool_budget_spent_turn,
    has_stored_web_search_results,
    summarize_tool_usage,
)

logger = logging.getLogger(__name__)

# Replies, counted from the newest, whose tool calls replay as full structured turns;
# older ones compress to a one-line usage note. As many as a chat keeps by default, so
# that a provider finds the last prompt again unchanged.
TOOL_HISTORY_MESSAGE_WINDOW = 10

MAX_WEB_SOURCES_IN_HISTORY = 20
WEB_QUOTE_HISTORY_CHARS = 500
WEB_SOURCES_HISTORY_NOTE = (
    "[A web search ran for this answer and returned results; the answer "
    "cited the sources below. Only their titles, URLs and quoted passages "
    "are kept in history, not the page text.]"
)


def _note(text: str) -> Dict[str, str]:
    """A user turn that DARE wrote, told apart from what the user said."""
    text = NOTE_TAG.sub(" ", text)
    return {"role": "user", "content": f"{DARE_NOTE_START}\n{text}\n{DARE_NOTE_END}"}


CHAT_BEGAN_EARLIER = _note(
    "This chat began earlier: its first messages are left out above. When the user asks "
    "about something of their own, or something said before, that you do not find, it "
    "was probably said there and not in a file. Look for it with a tool that searches "
    "past conversations if you have one. Otherwise say that you no longer see the start "
    "of this chat, and ask. Do not say that it was never said, and do not correct an "
    "earlier answer because you no longer see what it rests on."
)


def files_read_turn(names: List[str]) -> Dict[str, str]:
    """Note naming the files a user turn read in full, sent then and in every replay.

    Identical text both times keeps each prompt a prefix of the next, so caches hit.
    """
    return _note(
        f"Full text of {', '.join(names)} was in the prompt for this turn. "
        "File text is dropped from history after its turn, so later turns "
        "see only this note; answers on this turn were grounded in that "
        "text."
    )


def found_for_turn(found: List[str]) -> Dict[str, str]:
    """Note naming what DARE had found for a past question.

    Without it the model finds an answer with no trace of its source, and takes it
    back as made up.
    """
    return _note(
        f"DARE found this for the next question: {'; '.join(found)}. It was in the "
        "prompt for that turn and is dropped from history afterwards, so you see only "
        "this note. The answer was grounded in it: that you no longer see it is no "
        "reason to correct the answer."
    )


def _stages(reply: Optional[Message], kind: str) -> List[Dict[str, Any]]:
    """The stages of one kind in a reply's context trace."""
    trace = reply.context_trace if reply else None
    return (
        [stage for stage in trace["stages"] if stage["kind"] == kind] if trace else []
    )


def _files_read(reply: Optional[Message]) -> List[str]:
    """Names of the files a reply's context trace says were read in full."""
    return [
        file["name"]
        for stage in _stages(reply, "files")
        for file in stage["files"]
        if not file.get("sandbox")
    ]


def _found_for(reply: Optional[Message]) -> List[str]:
    """What search and memory had put in a reply's prompt, by its context trace.

    What the model searched for itself stands in its tool calls instead.
    """
    passages = [
        source
        for stage in _stages(reply, "retrieval")
        for source in stage.get("passages", [])
    ]
    found = [f"passages from {', '.join(passages)}"] if passages else []
    if any(stage.get("count") for stage in _stages(reply, "memory")):
        found.append("what it remembers about the user")
    return found


def _past_limit(total: int, limit: int, step: int) -> int:
    """How many of ``total``, the oldest first, are past ``limit``: ``step`` at a time."""
    past = max(0, total - limit)
    return past - past % step


@database_sync_to_async
def get_conversation_history(
    conversation: Conversation,
    limit: int = 10,
    before: Optional[Message] = None,
    replay_calls: bool = True,
    in_steps: bool = False,
) -> list:
    """Retrieves recent chat history for AI context, including tool turns and artifacts.

    The tool calls of a reply are replayed as structured tool turns (assistant
    ``tool_calls`` + ``role:"tool"`` results). Calls that are too old are named in a
    compact "[used tools: ...]" suffix instead.

    What a reply made stands there with its source, so that the model can change it by
    its parts: in the call that wrote it, or else in a note before the reply's text. A call
    that nobody could read is left out.

    Args:
        conversation: Conversation instance
        limit: Maximum number of messages to retrieve
        replay_calls: False for a model without tools, which refuses tool turns;
            it gets the compact suffix for every message
        in_steps: Let what leaves the history leave several turns at a time, so that a
            provider finds the prompt again in between. Up to half of ``limit`` more
            messages stay, and a note says when some are left out

    Returns:
        Flat list of message dictionaries in internal (OpenAI) format
    """
    messages = (
        Message.active_objects.filter(conversation=conversation)
        .prefetch_related(
            "files",
            # The full text of a tool result can be huge, and only its start or its
            # length is ever replayed.
            Prefetch(
                "mcp_tool_calls",
                queryset=MessageToolCall.objects.defer("model_text").annotate(
                    model_text_chars=Length("model_text"),
                    model_text_start=Left("model_text", TOOL_RESULT_HISTORY_MAX_CHARS),
                ),
            ),
            "web_search_sources",
        )
        .order_by("-created_at")
    )

    # History ends before the user turn that prompted ``before``, so
    # regenerating an older reply never sees the messages that followed it.
    # Without it, the newest two rows are the turn being answered.
    skip = 2
    if before is not None:
        prompt = messages.filter(
            sender_type=SenderType.PLAYER, created_at__lt=before.created_at
        ).first()
        messages = messages.filter(
            created_at__lt=prompt.created_at if prompt else before.created_at
        )
        skip = 0

    messages = messages[skip:]
    total = messages.count()
    left_out = 0
    if 0 < limit < 50:
        # Two at a time at least, a question and its answer.
        left_out = _past_limit(total, limit, 2 * max(1, limit // 4) if in_steps else 1)
    ordered = list(reversed(messages[: total - left_out]))
    replies = {
        prompt.id: reply
        for prompt, reply in zip(ordered, ordered[1:])
        if reply.sender_type == SenderType.AI_ASSISTANT
    }

    answers = [msg.id for msg in ordered if msg.sender_type == SenderType.AI_ASSISTANT]
    compressed = _past_limit(
        len(answers),
        TOOL_HISTORY_MESSAGE_WINDOW,
        TOOL_HISTORY_MESSAGE_WINDOW // 2 if in_steps else 1,
    )
    replayed = set(answers[compressed:] if replay_calls else [])
    things_made = ThingsMade(ordered)

    result: List[Dict[str, Any]] = []
    for msg in ordered:
        if msg.sender_type != SenderType.AI_ASSISTANT:
            parts = (
                [{"type": "text", "text": msg.message}] if msg.message.strip() else []
            )
            for attachment in msg.files.all():
                if (
                    attachment.media_type != "image"
                    or attachment.is_deleted
                    or not attachment.is_active
                ):
                    continue
                image = convert_file_to_base64_dict(attachment)
                if image:
                    parts.append(
                        {"type": "image_url", "image_url": {"url": image["preview"]}}
                    )
                else:
                    parts.append(
                        {
                            "type": "text",
                            "text": f"[Image attachment unavailable: {attachment.name}]",
                        }
                    )
            if not parts:
                continue
            files_read = _files_read(replies.get(msg.id))
            if files_read:
                result.append(files_read_turn(files_read))
            found = _found_for(replies.get(msg.id))
            if found:
                result.append(found_for_turn(found))
            content = (
                parts
                if any(part["type"] == "image_url" for part in parts)
                else "\n".join(part["text"] for part in parts)
            )
            result.append({"role": "user", "content": content})
            continue

        content = msg.message
        tool_calls = _past_calls(msg)
        shown_calls = [
            call
            for call in tool_calls
            if msg.id in replayed and things_made.can_show(call)
        ]

        if shown_calls:
            result.extend(
                build_history_tool_turns(
                    msg.id, shown_calls, _web_quotes(msg), things_made.sources
                )
            )
            # Tools that ran in the last allowed round mean the turn was cut
            # off there, and the model was told so before it answered.
            if max(call.round_index for call in tool_calls) >= MAX_TOOL_ROUNDS:
                result.append(build_tool_budget_spent_turn())
        # What a call made is named in the note below, not in the assistant's words.
        named_calls = [
            call
            for call in tool_calls
            if call not in shown_calls and call.tool_name != MAKE
        ]
        suffix = summarize_tool_usage(named_calls)
        content = "\n\n".join(part for part in (content, suffix) if part)

        if not has_stored_web_search_results(shown_calls):
            content = _append_web_sources(msg, content)

        note = things_made.note(msg.id, tool_calls, shown_calls)
        if note:
            result.append({"role": "user", "content": note})
        result.append({"role": "assistant", "content": content})

    # Last, where it is near the question and leaves the start as it is.
    if in_steps and left_out:
        result.append(CHAT_BEGAN_EARLIER)

    logger.info("[get_conversation_history] Returning %d turns", len(result))
    return result


def _past_calls(msg: Message) -> List[MessageToolCall]:
    # Whether the user allowed a tool back then says nothing about this turn.
    return [
        call
        for call in msg.mcp_tool_calls.all()
        if call.tool_name not in REQUESTED_TOOLS
    ]


def _web_quotes(msg: Message) -> str:
    """The passages a past answer quoted from its search results."""
    quoted = [
        f'- {source.url}: "{source.cited_text[:WEB_QUOTE_HISTORY_CHARS]}"'
        for source in msg.web_search_sources.all()[:MAX_WEB_SOURCES_IN_HISTORY]
        if source.cited_text
    ]
    return "Passages the answer quoted:\n" + "\n".join(quoted) + "\n" if quoted else ""


def _append_web_sources(msg: Message, content: str) -> str:
    """List the web sources a past answer drew on, with the passages it quoted.

    Hosted search results never reach history as tool turns, so without this
    the model sees a sourced answer with no trace of its sources and may
    disown it as fabricated.
    """
    sources = list(msg.web_search_sources.all()[:MAX_WEB_SOURCES_IN_HISTORY])
    if not sources:
        return content
    lines = []
    for source in sources:
        line = f"- {source.title} ({source.url})" if source.title else f"- {source.url}"
        if source.cited_text:
            line += f': "{source.cited_text[:WEB_QUOTE_HISTORY_CHARS]}"'
        lines.append(line)
    note = WEB_SOURCES_HISTORY_NOTE + "\n" + "\n".join(lines)
    return f"{content}\n\n{note}" if content else note
