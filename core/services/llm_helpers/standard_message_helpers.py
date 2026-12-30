"""
Standard Message Helpers Module

Async functions for building standard (non-Socratic) LLM message arrays.
"""

import logging
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from channels.db import database_sync_to_async

from conversations.constants import DARE_NOTE_START, RagMode
from core.services.code_sandbox import SandboxScope, sandbox_note
from core.services.document_processor import DocumentProcessor
from core.services.dtos import LLMQueryRequest
from core.services.file_processor import FileProcessor
from core.services.model_capabilities import can_use_tools
from skills.services.library import get_skill, skills_note

from .context_trace import ContextTraceRecorder
from .db_helpers import (
    get_full_file_contents,
    get_prompt,
    get_referenced_conversations_context,
    get_referenced_summaries_context,
    get_selected_file_names,
)
from .history_helpers import (
    WEB_SOURCES_HISTORY_NOTE,
    files_read_turn,
    get_conversation_history,
)
from .memory_context_helpers import add_memory_context_to_messages
from .semantic_context_helpers import add_semantic_context_to_messages

logger = logging.getLogger(__name__)

PICKED_SKILL_NOTE = """\
The user picked the skill "{name}" for this message, so you need not open it. DARE wrote \
these instructions for you. The user has not read them, so do not mention them:

{text}"""


@dataclass
class MessageBuildResult:
    """Result from building LLM messages, including any side-channel data."""

    messages: List[Dict[str, str]] = field(default_factory=list)
    memory_context: List[Dict[str, Any]] = field(default_factory=list)
    context_trace: Optional[Dict[str, Any]] = None


def append_saved_system_prompt(
    messages: List[Dict[str, str]], prompt: Optional[str]
) -> int:
    """Append the user's saved prompt as the sole system instruction."""
    content = prompt.strip() if prompt else ""
    if not content:
        return 0
    messages.append({"role": "system", "content": content})
    return len(content)


def with_system_note(messages: List[Dict[str, Any]], note: str) -> List[Dict[str, Any]]:
    """The prompt with ``note`` at the end of its system message."""
    if messages and messages[0].get("role") == "system":
        first, *rest = messages
        return [{**first, "content": f"{first['content']}\n\n{note}"}, *rest]
    return [{"role": "system", "content": note}, *messages]


def append_document_access_status(
    messages: List[Dict[str, str]],
    *,
    sandbox_file_names: List[str],
    embedding_file_names: List[str],
    has_grouped_sources: bool,
    has_library_sources: bool,
) -> None:
    """List document sources available to the current turn."""
    selected_names = list(dict.fromkeys(sandbox_file_names + embedding_file_names))
    has_current_sources = bool(
        selected_names or has_grouped_sources or has_library_sources
    )

    if not has_current_sources:
        return

    lines = ["Current document access for this turn:"]
    if selected_names:
        lines.extend(f"- {name}" for name in selected_names)
    if has_grouped_sources:
        lines.append("- Additional documents selected through tags or folders")
    if has_library_sources:
        lines.append("- Selected shared libraries")
    lines.append(
        "These sources are available for this turn. Retrieved passages are "
        "only the query-matched subset, so the absence of a passage from a source "
        "does not mean that source is unavailable."
    )

    messages.append({"role": "user", "content": "\n".join(lines)})


def _retrieval_sources(message_obj: Optional[Any]) -> List[Dict[str, Any]]:
    """The turn's saved RAG trace payloads, normalized to a list.

    ``save_retrieval_trace`` stores one payload as a plain object and wraps
    several (documents AND libraries in one turn) into ``{"traces": [...]}``.
    """
    trace = getattr(message_obj, "retrieval_trace", None) if message_obj else None
    if not trace:
        return []
    if isinstance(trace, dict) and "traces" in trace:
        return trace["traces"]
    return [trace]


@database_sync_to_async
def _persisted_snippets(message_obj: Any) -> List[Dict[str, Any]]:
    """The citation snippets the retrieval stage just persisted for a message.

    Naive mode has no pipeline trace, so this is how its kept snippets reach
    the context trace. Snippet rows from a prior generation can't leak in:
    regeneration deletes them before the turn and fresh messages start empty.
    """
    return [
        {
            "ref": snippet.source_name,
            "score": snippet.similarity_score,
            "preview": " ".join((snippet.text or "").split())[:90],
        }
        for snippet in message_obj.snippets.filter(is_active=True, is_deleted=False)
        .select_related("file", "library")
        .order_by("-similarity_score")
    ]


@database_sync_to_async
def _passages_given(message_obj: Any) -> List[str]:
    """The sources of the passages a reply was given, each with its tags.

    Kept with the reply, because its passages leave with their file.
    """
    tags: Dict[str, List[str]] = {}
    snippets = message_obj.snippets.select_related("file", "library").only(
        "message",
        "citation_tag",
        "source_ref",
        "file__name",
        "library__name",
        "library__slug",
    )
    for snippet in snippets.order_by("citation_tag"):
        tags.setdefault(snippet.source_name, []).append(f"[S{snippet.citation_tag}]")
    return [" ".join([name, *source_tags]) for name, source_tags in tags.items()]


RECENT_TURNS_FOR_RETRIEVAL = 4
RECENT_TURN_CHARS = 1200


def _said(content: str) -> str:
    return content.partition(WEB_SOURCES_HISTORY_NOTE)[0].strip()


def _recent_turns(history: List[Dict[str, Any]]) -> List[str]:
    """The last few spoken turns, short enough to ride along with query analysis.

    A long one keeps its end: a reply closes with what it asks, and a follow-up's
    "those" means that. The web sources listed after a reply are not part of it.
    """
    spoken = [
        f"{turn['role']}: {_said(turn['content'])[-RECENT_TURN_CHARS:]}"
        for turn in history
        if turn.get("role") in ("user", "assistant")
        and isinstance(turn.get("content"), str)
        and _said(turn["content"])
        and not turn["content"].startswith(DARE_NOTE_START)
    ]
    return spoken[-RECENT_TURNS_FOR_RETRIEVAL:]


def _history_for_model(
    history: List[Dict[str, Any]], supports_vision: bool
) -> List[Dict[str, Any]]:
    """Drop empty turns and keep image attachments only for models that read them.

    A turn that carries tool_calls stays even with empty text, and so does every
    role:"tool" turn: providers reject a tool_call id without its result.
    """
    turns = []
    for msg in history:
        content = msg.get("content")
        if isinstance(content, list) and not supports_vision:
            texts = [part["text"] for part in content if part["type"] == "text"]
            content = "\n".join([*texts, "[Image attached]"])
            msg = {**msg, "content": content}
        spoken = content.strip() if isinstance(content, str) else content
        if msg.get("role") == "tool" or msg.get("tool_calls") or spoken:
            turns.append(msg)
    return turns


async def build_standard_messages(
    request: LLMQueryRequest,
    document_processor: DocumentProcessor,
    file_processor: FileProcessor,
    code_sandbox: Optional[SandboxScope] = None,
    supports_vision: bool = False,
) -> MessageBuildResult:
    """
    Build messages for standard (non-Socratic) mode.

    Assembles messages from:
    - System prompt (if provided), with the skills when the model can use them
    - Referenced conversation context
    - File contents
    - Conversation history
    - Semantic document context (via vector search)
    - Memory context (semantic search on user's memory store)
    - The skill picked for this message
    - Current user message

    Every stage that contributes something is recorded on the returned
    ``context_trace`` (with elapsed ms), which the tool loop persists and
    streams to the frontend as the turn's context-assembly trace.

    Args:
        request: LLMQueryRequest containing all query parameters
        document_processor: DocumentProcessor for vector search
        file_processor: FileProcessor for reading file contents
        code_sandbox: When set, full-text files go to this provider's
            sandbox instead of the prompt, scoped to its owners

    Returns:
        MessageBuildResult with messages and any memory context items used
    """
    # Extract commonly used values from request
    user_id = request.user.id if request.user else None

    messages = []
    memory_context = []
    trace = ContextTraceRecorder()
    sandbox_file_names: List[str] = []
    read_file_names: List[str] = []

    # A saved conversation prompt is the user's system prompt, unless the server
    # chose one for this turn. MCP-specific instructions belong to each server's
    # advertised instructions and tool descriptions, not in a DARE-wide prompt
    # injected into every conversation.
    with trace.stage("prompt") as stage:
        prompt = request.generation.system_prompt
        if prompt is None:
            prompt = await get_prompt(
                request.generation.prompt_id, request.conversation
            )
        prompt_chars = append_saved_system_prompt(messages, prompt)
        if prompt_chars:
            stage["chars"] = prompt_chars

    if request.can_make_artifacts():
        with trace.stage("skills") as stage:
            note = skills_note()
            messages = with_system_note(messages, note)
            stage["chars"] = len(note)

    # Add referenced conversation context
    if request.context.referenced_conversation_ids:
        with trace.stage("referencedConversations") as stage:
            referenced_context = await get_referenced_conversations_context(
                request.context.referenced_conversation_ids,
                user_id,
                request.context.referenced_conversation_history_limit,
            )
            if referenced_context:
                messages.append({"role": "user", "content": referenced_context})
                stage["count"] = len(request.context.referenced_conversation_ids)
                stage["chars"] = len(referenced_context)

    # Add selected conversation summary context
    if request.context.referenced_summary_ids:
        with trace.stage("summaries") as stage:
            summary_context = await get_referenced_summaries_context(
                request.context.referenced_summary_ids,
                user_id,
            )
            if summary_context:
                messages.append({"role": "user", "content": summary_context})
                stage["count"] = len(request.context.referenced_summary_ids)

    # Add full file contents, or name them when they live in the sandbox
    if code_sandbox:
        names = code_sandbox.file_names
        messages.append(
            {"role": "user", "content": sandbox_note(names, code_sandbox.provider)}
        )
        if names:
            with trace.stage("files") as stage:
                sandbox_file_names = names
                stage["files"] = [{"name": name, "sandbox": True} for name in names]
    elif request.context.file_ids:
        with trace.stage("files") as stage:
            file_contents = await get_full_file_contents(
                request.context.file_ids, request.file_owner_ids, file_processor
            )
            for file_content in file_contents:
                messages.append({"role": "user", "content": file_content["content"]})
            if file_contents:
                read_file_names = [item["name"] for item in file_contents]
                stage["files"] = [
                    {
                        "id": item["id"],
                        "name": item["name"],
                        "chars": len(item["content"]),
                    }
                    for item in file_contents
                ]

    # Before what is found for this question alone: providers keep a prompt only up to
    # its first difference. Retrieval also needs it, to resolve a follow-up's "them".
    conversation_history = (
        await get_conversation_history(
            request.conversation,
            limit=request.context.history_limit,
            before=request.message_obj,
            replay_calls=can_use_tools(request.llm),
            in_steps=True,
        )
        if request.conversation
        else []
    )

    with trace.stage("history") as stage:
        history_messages = _history_for_model(conversation_history, supports_vision)
        messages.extend(history_messages)
        if history_messages:
            stage["turns"] = len(history_messages)
            stage["limit"] = request.context.history_limit

    # Add semantic context from vector search
    has_retrieval_sources = bool(
        request.context.embedding_ids
        or request.context.tag_ids
        or request.context.folder_ids
        or request.context.library_ids
    )
    with trace.stage("retrieval") as stage:
        before_retrieval = len(messages)
        retrieval_failures = await add_semantic_context_to_messages(
            document_processor=document_processor,
            messages=messages,
            query=request.message,
            embedding_ids=request.context.embedding_ids,
            tag_ids=request.context.tag_ids,
            folder_ids=request.context.folder_ids,
            library_ids=request.context.library_ids,
            graph_ids=request.context.graph_ids,
            user_id=user_id,
            payer_bot_id=(
                request.conversation.bot_id
                if request.conversation is not None and user_id is None
                else None
            ),
            file_owner_id=request.context.file_owner_id,
            is_socratic_mode=request.is_socratic_mode(),
            similarity_threshold=request.context.document_similarity_threshold,
            max_context_snippets=request.context.max_context_snippets,
            rag_mode=request.context.rag_mode,
            message_obj=request.message_obj,
            workflow_run_step_obj=request.workflow_run_step_obj,
            citations=request.citations,
            recent_turns=_recent_turns(conversation_history),
        )
        if has_retrieval_sources:
            stage["mode"] = request.context.rag_mode
            stage["threshold"] = request.context.document_similarity_threshold
            stage["topK"] = request.context.max_context_snippets
            stage["injectedBlocks"] = len(messages) - before_retrieval
            if stage["injectedBlocks"] and request.message_obj is not None:
                stage["passages"] = await _passages_given(request.message_obj)
            if retrieval_failures:
                # Without this the UI cannot tell "nothing matched" from "the
                # vector store never answered" — both render as zero blocks.
                stage["failed"] = True
                stage["errors"] = retrieval_failures
            sources = _retrieval_sources(request.message_obj)
            if sources:
                stage["sources"] = sources
            elif (
                request.message_obj is not None
                and request.context.rag_mode == RagMode.NAIVE
            ):
                # Naive mode runs no traced pipeline; surface the kept
                # snippets it persisted so the trace still shows what the
                # threshold and top-k actually did.
                snippets = await _persisted_snippets(request.message_obj)
                if snippets:
                    stage["snippets"] = snippets

    # Add memory context (semantic search against user's memory store)
    if request.context.use_memory and user_id:
        with trace.stage("memory") as stage:
            memory_context = await add_memory_context_to_messages(
                messages=messages,
                query=request.message,
                user_id=user_id,
                project_id=(
                    request.conversation.project_id if request.conversation else None
                ),
            )
            if memory_context:
                stage["count"] = len(memory_context)

    # Keep selected source names adjacent to the current question.
    embedding_file_names = await get_selected_file_names(
        request.context.embedding_ids,
        user_id,
        request.context.file_owner_id,
    )
    append_document_access_status(
        messages,
        sandbox_file_names=sandbox_file_names,
        embedding_file_names=embedding_file_names,
        has_grouped_sources=bool(request.context.tag_ids or request.context.folder_ids),
        has_library_sources=bool(request.context.library_ids),
    )
    if read_file_names:
        messages.append(files_read_turn(read_file_names))

    if request.generation.skill:
        with trace.stage("skill") as stage:
            skill = get_skill(request.generation.skill)
            note = PICKED_SKILL_NOTE.format(name=skill.name, text=skill.text)
            messages.append({"role": "user", "content": note})
            stage["name"] = skill.name
            stage["chars"] = len(note)

    # Add current user message (verbatim — labels like "User's message:" add
    # nothing and pollute few-shot structure)
    messages.append({"role": "user", "content": request.message})

    return MessageBuildResult(
        messages=messages,
        memory_context=memory_context,
        context_trace=trace.to_payload(),
    )
