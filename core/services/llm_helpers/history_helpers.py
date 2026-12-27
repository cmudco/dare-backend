"""
Conversation-history builders for LLM context.

Rebuilds prior turns in the internal (OpenAI) message format. Assistant
messages that used tools replay as structured tool turns — the
assistant-with-``tool_calls`` turn followed by its ``role:"tool"`` results —
reconstructed from persisted ``MessageToolCall`` rows, instead of the old
"--- Tool Results ---" prose. Only the most recent tool-using messages get
the full replay; older ones compress to a one-line usage note to protect
the token budget.
"""

import logging
from typing import Any, Dict, List, Optional

from channels.db import database_sync_to_async
from django.db.models import Prefetch
from django.db.models.functions import Left, Length

from artifacts.domain.kinds import KINDS
from artifacts.models import Artifact
from conversations.constants import (
    MAX_TOOL_ROUNDS,
    TOOL_RESULT_HISTORY_MAX_CHARS,
    SenderType,
)
from conversations.models import Conversation, Message, MessageToolCall
from core.services.provider_tool_requests import REQUESTED_TOOLS

from .db_helpers import convert_file_to_base64_dict
from .tool_turn_helpers import (
    build_history_tool_turns,
    build_tool_budget_spent_turn,
    has_stored_web_search_results,
    summarize_tool_usage,
)

logger = logging.getLogger(__name__)

# How much of an artifact's source the model sees again: whole pages, so that it can
# change them by their parts.
MAX_ARTIFACT_CONTENT_IN_CONTEXT = 24_000

# Assistant messages (counted from the newest) whose tool calls replay as
# full structured turns; older ones compress to a one-line usage note.
TOOL_HISTORY_MESSAGE_WINDOW = 6

MAX_WEB_SOURCES_IN_HISTORY = 20
WEB_QUOTE_HISTORY_CHARS = 500
WEB_SOURCES_HISTORY_NOTE = (
    "[A web search ran for this answer and returned results; the answer "
    "cited the sources below. Only their titles, URLs and quoted passages "
    "are kept in history, not the page text.]"
)


def files_read_turn(names: List[str]) -> Dict[str, str]:
    """Note naming the files a user turn read in full, sent then and in every replay.

    Identical text both times keeps each prompt a prefix of the next, so caches hit.
    """
    return {
        "role": "user",
        "content": (
            f"[Full text of {', '.join(names)} was in the prompt for this turn. "
            "File text is dropped from history after its turn, so later turns "
            "see only this note; answers on this turn were grounded in that "
            "text.]"
        ),
    }


def _files_read(reply: Optional[Message]) -> List[str]:
    """Names of the files a reply's context trace says were read in full."""
    trace = reply.context_trace if reply else None
    if not trace:
        return []
    return [
        file["name"]
        for stage in trace["stages"]
        if stage["kind"] == "files"
        for file in stage["files"]
        if not file.get("sandbox")
    ]


@database_sync_to_async
def get_conversation_history(
    conversation: Conversation,
    limit: int = 10,
    before: Optional[Message] = None,
    replay_calls: bool = True,
) -> list:
    """Retrieves recent chat history for AI context, including tool turns and artifacts.

    Assistant messages that made tool calls are replayed as structured tool
    turns (assistant ``tool_calls`` + ``role:"tool"`` results) when they fall
    inside ``TOOL_HISTORY_MESSAGE_WINDOW``; outside it their text carries a
    compact "[used tools: ...]" suffix instead.

    For assistant messages with artifacts, includes the LATEST VERSION of each
    artifact group to enable intelligent inline edits using string replacement.

    Args:
        conversation: Conversation instance
        limit: Maximum number of messages to retrieve
        replay_calls: False for a model without tools, which refuses tool turns;
            it gets the compact suffix for every message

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
            "artifacts__group__latest_version",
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

    if limit >= 50:
        messages = messages[skip:]
    else:
        messages = messages[skip : limit + skip] if limit > 0 else messages[skip:]

    ordered = list(reversed(messages))
    replies = {
        prompt.id: reply
        for prompt, reply in zip(ordered, ordered[1:])
        if reply.sender_type == SenderType.AI_ASSISTANT
    }

    # Rank assistant messages from the newest backwards to apply the window.
    assistant_recency: Dict[int, int] = {}
    rank = 0
    for msg in reversed(ordered):
        if msg.sender_type == SenderType.AI_ASSISTANT:
            assistant_recency[msg.id] = rank
            rank += 1

    # Track artifact groups to only include latest version once
    included_artifact_groups = set()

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
            content = (
                parts
                if any(part["type"] == "image_url" for part in parts)
                else "\n".join(part["text"] for part in parts)
            )
            result.append({"role": "user", "content": content})
            continue

        content = msg.message
        # Whether the user allowed a tool back then says nothing about this turn.
        tool_calls = [
            call
            for call in msg.mcp_tool_calls.all()
            if call.tool_name not in REQUESTED_TOOLS
        ]
        replayed = (
            replay_calls
            and bool(tool_calls)
            and assistant_recency.get(msg.id, 0) < TOOL_HISTORY_MESSAGE_WINDOW
        )

        if replayed:
            result.extend(
                build_history_tool_turns(msg.id, tool_calls, _web_quotes(msg))
            )
            # Tools that ran in the last allowed round mean the turn was cut
            # off there, and the model was told so before it answered.
            if max(call.round_index for call in tool_calls) >= MAX_TOOL_ROUNDS:
                result.append(build_tool_budget_spent_turn())
        elif tool_calls:
            suffix = summarize_tool_usage(tool_calls)
            content = "\n\n".join(part for part in (content, suffix) if part)

        if not (replayed and has_stored_web_search_results(tool_calls)):
            content = _append_web_sources(msg, content)

        content = _append_artifact_context(msg, content, included_artifact_groups)
        result.append({"role": "assistant", "content": content})

    logger.info(
        f"[get_conversation_history] Returning {len(result)} turns, "
        f"{len(included_artifact_groups)} artifact groups included"
    )
    return result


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


def _append_artifact_context(
    msg: Message, content: str, included_artifact_groups: set
) -> str:
    """Attach the latest version of each of the message's artifact groups."""
    artifacts = msg.artifacts.filter(is_deleted=False)
    for artifact in artifacts:
        group = artifact.group
        group_id = group.id

        # Skip if we've already included the latest version from this group
        if group_id in included_artifact_groups:
            logger.debug(
                f"[get_conversation_history] Skipping artifact #{artifact.id} "
                f"(group {group_id} already included)"
            )
            continue
        included_artifact_groups.add(group_id)

        # Use the LATEST version from the group, not the version attached to this message
        latest_artifact = group.latest_version
        if not latest_artifact:
            latest_artifact = artifact  # Fallback to current if no latest set

        artifact_context = _format_artifact_for_history(latest_artifact)
        content = f"{content}\n\n{artifact_context}"
        logger.info(
            f"[get_conversation_history] Including artifact #{latest_artifact.id} "
            f"(kind={latest_artifact.kind}, v{latest_artifact.version}, group={group_id}) "
            f"as LATEST version in message {msg.id}"
        )
    return content


def _format_artifact_for_history(artifact: "Artifact") -> str:
    """Format a single artifact for inclusion in conversation history.

    Provides structured context that helps the LLM understand:
    - Artifact identity (ID, title, group)
    - Type and version for context
    - Complete content for string-based modifications, unless it is a finished file

    Args:
        artifact: Artifact model instance

    Returns:
        Formatted string with artifact metadata and content
    """
    header = f"""[Artifact #{artifact.id}] {artifact.title}
Type: {artifact.kind} | Version: v{artifact.version} | Group: {artifact.group_id}"""
    if not KINDS[artifact.kind].in_lists:
        return header

    # Truncate very large artifacts to prevent context explosion
    content_to_include = artifact.content
    if len(content_to_include) > MAX_ARTIFACT_CONTENT_IN_CONTEXT:
        content_to_include = (
            content_to_include[:MAX_ARTIFACT_CONTENT_IN_CONTEXT]
            + f"\n... [truncated, {len(artifact.content)} total chars]"
        )

    return f"""{header}
--- Content ---
{content_to_include}
--- End Content ---"""
