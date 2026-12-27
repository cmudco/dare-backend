"""Builder pattern for constructing LLMQueryRequest from dictionaries."""

from dataclasses import replace
from typing import AbstractSet, Any, Dict, Optional, Set, Tuple

from artifacts.constants import ARTIFACT_TOOL_NAMES
from conversations.constants import SOCRATIC_HISTORY_LIMIT, RagMode
from core.services.image_formats import to_provider_data_url
from core.services.model_capabilities import can_use_tools
from users.constants import AuthSourceChoice

from .context_dto import ContextConfig
from .generation_dto import GenerationConfig
from .media_dto import MediaConfig
from .request_dto import LLMQueryRequest
from .socratic_dto import SocraticConfig

# Socratic models need room for a full answer; reasoning shares the output budget.
SOCRATIC_MIN_MAX_TOKENS = 32000

# The source of a page or a deck is one argument of a tool call; a lower cap cuts the
# call off and nothing gets made. The skills were tested with this much room.
ARTIFACT_MIN_MAX_TOKENS = 16000

# What the payload may ask for and a model without tools goes without.
_NEEDS_TOOLS = {
    "artifacts_enabled": False,
    "skill": None,
    "mcp_server_ids": [],
    "dare_tool_slugs": [],
}

# Tools that belong to the memory feature and are switched by its toggle
# rather than chosen from the tool drawer.
MEMORY_TOOL_SLUGS = frozenset({"search_sessions"})


def _switched(slugs: Set[str], names: AbstractSet[str], on: bool) -> Set[str]:
    """``slugs`` with the tools of a switch, or without them: it owns its tools,
    whatever the payload's own list says."""
    return slugs | names if on else slugs - names


def _provider_ready(image: Dict[str, Any]) -> Dict[str, Any]:
    """A chat image re-encoded as PNG when no provider accepts its format."""
    preview = image.get("preview", "")
    converted = to_provider_data_url(preview)
    if converted == preview:
        return image
    return {**image, "preview": converted, "type": "image/png"}


def resolve_agentic_rag(
    context: ContextConfig, has_tools: bool, selected_slugs: set
) -> ContextConfig:
    """Resolve agentic RAG for a request being built.

    Agentic mode exposes retrieval as the ``search_documents`` tool the model
    calls on demand instead of pre-injecting context. Fall back to advanced
    pre-injection when there is nothing to search or the model cannot call
    tools, so agentic never silently disables RAG. Mutates
    ``selected_slugs`` in place; returns the (possibly downgraded) context.
    """
    if context.rag_mode != RagMode.AGENTIC:
        return context
    has_sources = bool(
        context.embedding_ids
        or context.tag_ids
        or context.folder_ids
        or context.library_ids
    )
    if has_sources and has_tools:
        selected_slugs.add("search_documents")
        return context
    return replace(context, rag_mode=RagMode.ADVANCED)


class LLMQueryRequestBuilder:
    """Builder pattern for constructing LLMQueryRequest from dictionaries.

    Useful for converting WebSocket message data or API payloads into typed DTOs.
    """

    @staticmethod
    def from_message_data(
        message: str,
        user: Any,
        message_data: Dict[str, Any],
        conversation: Optional[Any] = None,
        llm: Optional[Any] = None,
        message_obj: Optional[Any] = None,
        workflow_run_step_obj: Optional[Any] = None,
        platform: Optional[str] = None,
        held_tools: Tuple[str, ...] = (),
    ) -> LLMQueryRequest:
        """Build LLMQueryRequest from WebSocket message data.

        Args:
            message: User's message text
            user: User model instance
            message_data: Dictionary from WebSocket payload or API request
            conversation: Optional Conversation model instance
            llm: Optional LLM model instance
            message_obj: Optional Message model instance
            workflow_run_step_obj: Optional WorkflowRunStep instance
            platform: Platform name (for Socratic mode detection)
            held_tools: Provider tools the model must ask the user for first

        Returns:
            Fully constructed LLMQueryRequest with conversation defaults applied
        """
        has_tools = can_use_tools(llm)
        if not has_tools:
            message_data = {**message_data, **_NEEDS_TOOLS}
            held_tools = ()

        # Build context config
        context = ContextConfig(
            file_ids=message_data.get("file_ids", []),
            embedding_ids=message_data.get("embedding_ids", []),
            file_owner_id=message_data.get("file_owner_id"),
            media_ids=message_data.get("media_ids", []),
            tag_ids=message_data.get("tag_ids", []),
            folder_ids=message_data.get("folder_ids", []),
            library_ids=message_data.get("library_ids", []),
            graph_ids=message_data.get("graph_ids", []),
            referenced_conversation_ids=message_data.get(
                "referenced_conversation_ids", []
            ),
            referenced_conversation_history_limit=message_data.get(
                "referenced_conversation_history_limit", 10
            ),
            referenced_summary_ids=message_data.get("referenced_summary_ids", []),
            max_context_snippets=message_data.get("max_context_snippets", 4),
            document_similarity_threshold=message_data.get(
                "document_similarity_threshold", 0.5
            ),
            rag_mode=message_data.get(
                "rag_mode", getattr(conversation, "rag_mode", "advanced")
            ),
            history_limit=message_data.get("history_limit", 20),
            use_memory=bool(message_data.get("use_memory", False)),
        )

        # Detect Socratic bots platform BEFORE building generation config
        is_socratic_bots = (
            platform == AuthSourceChoice.SOCRATIC_BOTS if platform else False
        )
        bot_meta = message_data.get("bot_meta", {})
        socratic_enabled = is_socratic_bots and not message_data.get("prompt_id")
        if is_socratic_bots:
            context = replace(
                context,
                history_limit=message_data.get(
                    "socratic_history_limit", SOCRATIC_HISTORY_LIMIT
                ),
            )

        # Get max_tokens from message_data with default
        max_tokens = message_data.get("max_tokens", 8000)

        if is_socratic_bots:
            max_tokens = max(max_tokens, SOCRATIC_MIN_MAX_TOKENS)

        skill = message_data.get("skill")
        makes_artifacts = bool(message_data.get("artifacts_enabled") or skill)
        requested_slugs = message_data.get("dare_tool_slugs") or []

        # The tool loop is shared with DARE chat, so gate defensively at the
        # boundary: Socratic Bots is a retrieval-only surface — no artifacts,
        # no MCP, whatever the payload claims.
        if is_socratic_bots:
            skill, makes_artifacts = None, False
            requested_slugs = [s for s in requested_slugs if s == "search_documents"]

        if makes_artifacts:
            max_tokens = max(max_tokens, ARTIFACT_MIN_MAX_TOKENS)

        # Build generation config
        generation = GenerationConfig(
            temperature=message_data.get("temperature", 0.7),
            effort=message_data.get("effort"),
            max_tokens=max_tokens,
            prompt_id=message_data.get("prompt_id"),
            system_prompt=message_data.get("system_prompt"),
            web_search_enabled=message_data.get("web_search_enabled", False),
            web_fetch_enabled=message_data.get("web_fetch_enabled", False),
            code_sandbox_enabled=message_data.get("code_sandbox_enabled", False),
            held_tools=held_tools,
            image_generation_enabled=message_data.get(
                "image_generation_enabled", False
            ),
            image_generation_settings=message_data.get("image_generation_settings"),
            audio_transcription_enabled=message_data.get(
                "audio_transcription_enabled", False
            ),
            audio_transcription_settings=message_data.get(
                "audio_transcription_settings"
            ),
            structured_spec=message_data.get("structured_spec"),
            skill=skill,
        )

        # Build media config
        media = MediaConfig(
            images=[_provider_ready(image) for image in message_data.get("images", [])],
            media_ids=message_data.get("media_ids", []),
        )

        # Build Socratic config
        socratic = SocraticConfig(
            enabled=socratic_enabled,
            advanced_mode=bool(message_data.get("is_advanced")),
            bot_meta=bot_meta,
        )

        # Extract MCP server IDs from frontend payload
        mcp_server_ids = (
            () if is_socratic_bots else tuple(message_data.get("mcp_server_ids") or [])
        )

        selected_slugs = set(requested_slugs)

        # Anonymous (public bot) sessions never run the agentic tool loop:
        # downgrade before resolution so no tool slug is ever added for them.
        if is_socratic_bots and user is None and context.rag_mode == RagMode.AGENTIC:
            context = replace(context, rag_mode=RagMode.ADVANCED)

        context = resolve_agentic_rag(context, has_tools, selected_slugs)

        selected_slugs = _switched(
            selected_slugs, ARTIFACT_TOOL_NAMES, on=makes_artifacts
        )
        selected_slugs = _switched(
            selected_slugs, MEMORY_TOOL_SLUGS, on=has_tools and context.use_memory
        )

        dare_tool_slugs = tuple(selected_slugs)

        # Build request
        request = LLMQueryRequest(
            message=message,
            conversation=conversation,
            user=user,
            llm=llm,
            context=context,
            generation=generation,
            media=media,
            socratic=socratic,
            message_obj=message_obj,
            workflow_run_step_obj=workflow_run_step_obj,
            mcp_server_ids=mcp_server_ids,
            dare_tool_slugs=dare_tool_slugs,
        )

        # Message-level settings from frontend always take precedence.
        # Keeping the call for code clarity and potential future use.
        if conversation:
            request = request.with_conversation_defaults(conversation)

        return request

    @staticmethod
    def from_workflow_data(
        message: str,
        user: Any,
        llm: Optional[Any] = None,
        file_ids: Optional[list] = None,
        embedding_ids: Optional[list] = None,
        tag_ids: Optional[list] = None,
        folder_ids: Optional[list] = None,
        prompt_id: Optional[str] = None,
        temperature: float = 0.7,
        effort: Optional[str] = None,
        max_tokens: int = 8000,
        max_context_snippets: int = 4,
        document_similarity_threshold: float = 0.5,
        workflow_run_step_obj: Optional[Any] = None,
        structured_spec: Optional[Dict[str, Any]] = None,
        web_search_enabled: bool = False,
        file_owner_id: Optional[int] = None,
        rag_mode: str = RagMode.NAIVE,
        library_ids: Optional[list] = None,
        web_fetch_enabled: bool = False,
        mcp_server_ids: Optional[list] = None,
        artifacts_enabled: bool = False,
    ) -> LLMQueryRequest:
        """Build LLMQueryRequest from workflow execution data.

        Args:
            message: User's message text
            user: User model instance
            llm: Optional LLM model instance
            file_ids: Full file content IDs
            embedding_ids: File IDs for semantic search
            tag_ids: Tag IDs to fetch files
            folder_ids: Folder IDs to fetch files
            prompt_id: Custom prompt template ID
            temperature: Sampling temperature
            effort: Optional model effort override
            max_tokens: Maximum tokens in response
            max_context_snippets: Max snippets to retrieve
            document_similarity_threshold: Similarity threshold
            workflow_run_step_obj: WorkflowRunStep instance
            structured_spec: JSON schema for structured output
            web_search_enabled: Enable web search for this step
            file_owner_id: Original owner's user ID for cross-user embedding access
            rag_mode: Retrieval mode for the step (naive/advanced/agentic)
            library_ids: Shared library IDs to retrieve context from
            web_fetch_enabled: Enable provider web fetch for this step
            mcp_server_ids: Connected MCP servers whose tools the step may call
            artifacts_enabled: Let the step make things

        Returns:
            Fully constructed LLMQueryRequest for workflow execution
        """
        has_tools = can_use_tools(llm)
        makes_artifacts = has_tools and artifacts_enabled
        if makes_artifacts:
            max_tokens = max(max_tokens, ARTIFACT_MIN_MAX_TOKENS)

        context = ContextConfig(
            file_ids=file_ids or [],
            embedding_ids=embedding_ids or [],
            media_ids=[],  # Workflows don't use media files
            tag_ids=tag_ids or [],
            folder_ids=folder_ids or [],
            library_ids=library_ids or [],
            max_context_snippets=max_context_snippets,
            document_similarity_threshold=document_similarity_threshold,
            history_limit=0,  # Workflows don't use conversation history
            file_owner_id=file_owner_id,
            rag_mode=rag_mode,
        )

        generation = GenerationConfig(
            temperature=temperature,
            effort=effort,
            max_tokens=max_tokens,
            prompt_id=prompt_id,
            structured_spec=structured_spec,
            web_search_enabled=web_search_enabled,
            web_fetch_enabled=web_fetch_enabled,
        )

        selected_slugs = _switched(set(), ARTIFACT_TOOL_NAMES, on=makes_artifacts)
        context = resolve_agentic_rag(context, has_tools, selected_slugs)

        return LLMQueryRequest(
            message=message,
            conversation=None,  # Workflows don't have conversations
            user=user,
            llm=llm,
            context=context,
            generation=generation,
            workflow_run_step_obj=workflow_run_step_obj,
            mcp_server_ids=tuple(mcp_server_ids or []) if has_tools else (),
            dare_tool_slugs=tuple(selected_slugs),
        )
