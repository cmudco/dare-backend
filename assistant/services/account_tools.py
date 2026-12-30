"""The account tools the assistant calls on the user's behalf.

Every query is scoped to the authenticated user passed in by the tool loop;
ids in the model's arguments only select among that user's own records.
"""

from dataclasses import dataclass
from typing import Any, Callable, Dict, FrozenSet, Optional

from django.db.models import Count
from django.db.models.functions import Left
from jsonschema import Draft202012Validator
from jsonschema.exceptions import best_match

from assistant.constants import (
    FILE_START_CHARS,
    LIST_CONVERSATIONS_DEFAULT_LIMIT,
    LIST_FILES_DEFAULT_LIMIT,
)
from assistant.domain import tool_schemas as schemas
from assistant.services.agent_builder import list_my_models, search_my_prompts
from assistant.services.feature_tools import (
    get_usage_breakdown,
    list_my_connections,
    list_my_graphs,
    list_my_research,
    list_my_workflows,
)
from assistant.services.proposal_service import propose_changes, run_action
from assistant.services.suggestion_service import account_suggestions
from billing.constants import UserWalletPreferenceTypeChoice
from billing.models import UserWalletPreference, Wallet
from conversations.constants import (
    RAG_MODE_NAMES,
    ConversationSource,
    ProviderTool,
    SenderType,
    ToolCallStatus,
)
from conversations.models import Conversation, Message, MessageToolCall
from conversations.services.interaction_policy import rules_for
from feature_flags.constants import ENABLE_MCP, ENABLE_RAG, ENABLE_RESEARCH
from feature_flags.services import resolve_flags_for_user
from files.constants import FileStatus
from files.models import File
from knowledge_graph.models import KnowledgeGraph
from mcp.services.dare_actions import search_actions
from projects.services.project_service import owned_projects
from users.constants import InteractionMode
from users.services.stats_service import get_user_stats

_FILE_STATUS_BY_NAME = {
    "processing": FileStatus.PROCESSING,
    "processed": FileStatus.PROCESSED,
    "failed": FileStatus.FAILED,
    "needs_ocr": FileStatus.NEEDS_OCR,
}


@dataclass(frozen=True)
class AccountTool:
    schema: Dict[str, Any]
    run: Callable[[Any, Dict[str, Any]], Dict[str, Any]]
    # Offered only to users who have this feature turned on.
    flag: str = ""

    @property
    def name(self) -> str:
        return self.schema["function"]["name"]


def tools_for(user) -> FrozenSet[str]:
    """The account tools this user may be offered: none for a feature that is off
    for them."""
    flags = resolve_flags_for_user(user)
    return frozenset(
        name
        for name, tool in ACCOUNT_TOOLS.items()
        if not tool.flag or flags.get(tool.flag)
    )


def execute_account_tool(name: str, arguments: Dict[str, Any], user) -> Dict[str, Any]:
    tool, given = ACCOUNT_TOOLS[name], _without_blanks(arguments)
    parameters = Draft202012Validator(tool.schema["function"]["parameters"])
    problem = best_match(parameters.iter_errors(given))
    if problem:
        where = ".".join(map(str, problem.absolute_path))
        return {"success": False, "error": f"{where} {problem.message}".strip()}
    return tool.run(user, given)


def _without_blanks(value: Any) -> Any:
    """Models may write null or {} for what they leave out."""
    if isinstance(value, dict):
        cleaned = {key: _without_blanks(item) for key, item in value.items()}
        return {key: item for key, item in cleaned.items() if item not in (None, {})}
    if isinstance(value, list):
        return [_without_blanks(item) for item in value]
    return value


def _show(user, arguments: Dict[str, Any]) -> Dict[str, Any]:
    """The app reads the call itself: a tour to start, next steps to offer."""
    return {"success": True}


def _search_actions(user, arguments: Dict[str, Any]) -> Dict[str, Any]:
    return {"success": True, **search_actions(user, arguments["query"])}


def _account_overview(user, _) -> Dict[str, Any]:
    wallet = Wallet.objects.filter(user=user).first()
    preference = UserWalletPreference.objects.filter(user=user).first()
    active_wallet = (
        preference.get_active_wallet_type_display()
        if preference
        else UserWalletPreferenceTypeChoice.DARE.label
    )
    return {
        "success": True,
        "stats": get_user_stats(user),
        "dare_wallet_balance_usd": str(wallet.balance) if wallet else None,
        "chat_billed_to": active_wallet,
    }


def _list_files(user, arguments: Dict[str, Any]) -> Dict[str, Any]:
    files = File.active_objects.filter(user=user, is_media=False)
    status = arguments.get("status", "all")
    if status != "all":
        files = files.filter(status=_FILE_STATUS_BY_NAME[status])
    name_contains = arguments.get("name_contains", "").strip()
    if name_contains:
        files = files.filter(name__icontains=name_contains)
    total = files.count()
    limit = arguments.get("limit", LIST_FILES_DEFAULT_LIMIT)
    rows = (
        files.defer("extracted_text", "document_model")
        .annotate(start=Left("extracted_text", FILE_START_CHARS))
        .prefetch_related("tags", "folders")
        .order_by("-created_at")[:limit]
    )
    return {
        "success": True,
        "total_matching": total,
        "files": [
            {
                "id": file.id,
                "name": file.name,
                "status": file.get_status_display(),
                "stage": (
                    file.get_processing_stage_display()
                    if file.status == FileStatus.PROCESSING
                    else None
                ),
                "error": file.error_message or None,
                "tags": [tag.label for tag in file.tags.all()],
                "folders": [folder.name for folder in file.folders.all()],
                "uploaded_at": file.created_at.date().isoformat(),
                **({"starts_with": file.start} if arguments.get("with_start") else {}),
            }
            for file in rows
        ],
    }


def _list_projects(user, _) -> Dict[str, Any]:
    projects = owned_projects(user).annotate(
        file_count=Count("files", distinct=True),
        folder_count=Count("folders", distinct=True),
    )
    return {
        "success": True,
        "projects": [
            {
                "id": project.id,
                "name": project.name,
                "description": project.description,
                "chats": project.conversation_count,
                "files": project.file_count,
                "folders": project.folder_count,
            }
            for project in projects
        ],
    }


def _list_conversations(user, arguments: Dict[str, Any]) -> Dict[str, Any]:
    chats = Conversation.active_objects.filter(
        user=user, source=ConversationSource.DARE
    )
    project = arguments.get("project", "").strip().lower()
    if project == "none":
        chats = chats.filter(project=None)
    elif project:
        if not project.isdigit():
            return {"success": False, "error": "project must be 'none' or an id."}
        chats = chats.filter(project_id=int(project))
    title_contains = arguments.get("title_contains", "").strip()
    if title_contains:
        chats = chats.filter(title__icontains=title_contains)
    total = chats.count()
    limit = arguments.get("limit", LIST_CONVERSATIONS_DEFAULT_LIMIT)
    rows = chats.select_related("project").order_by("-updated_at")[:limit]
    return {
        "success": True,
        "total_matching": total,
        "conversations": [
            {
                "id": chat.conversation_id,
                "title": chat.title,
                "project": chat.project.name if chat.project else None,
                "updated_at": chat.updated_at.date().isoformat(),
            }
            for chat in rows
        ],
    }


def _conversation(user, arguments: Dict[str, Any]) -> Dict[str, Any]:
    conversation = (
        Conversation.active_objects.filter(
            user=user, conversation_id=arguments["conversation_id"]
        )
        .select_related("selected_model", "prompt", "project")
        .prefetch_related("selected_mcp_servers")
        .first()
    )
    if conversation is None:
        return {"success": False, "error": "Conversation not found."}
    rules = rules_for(conversation.pk)
    enabled_tools = [
        tool.label.lower() for tool in ProviderTool if tool in rules.provider_tools
    ] + [
        label
        for label, enabled in (
            ("image generation", conversation.image_generation_enabled),
            ("audio transcription", conversation.audio_transcription_enabled),
            ("visuals and files", conversation.artifacts_enabled),
            ("memory", conversation.memory_enabled),
        )
        if enabled
    ]
    reply = _latest_reply(conversation)
    return {
        "success": True,
        "title": conversation.title,
        "model": (
            conversation.selected_model.name if conversation.selected_model else None
        ),
        "latest_reply_model": reply
        and (reply.llm.name if reply.llm else reply.litellm_model_name),
        "latest_reply_line_up": _line_up(reply),
        "interaction_mode": str(InteractionMode(rules.mode).label),
        "how_it_searches_files": RAG_MODE_NAMES[conversation.rag_mode],
        "saved_prompt": conversation.prompt.title if conversation.prompt else None,
        "project": conversation.project.name if conversation.project else None,
        "knowledge_graphs": list(
            KnowledgeGraph.objects.filter(
                user=user, pk__in=conversation.selected_graph_ids
            ).values_list("name", flat=True)
        ),
        "searchable_folders": len(conversation.selected_folder_ids),
        "full_text_folders": len(conversation.selected_read_folder_ids),
        "searchable_files": len(conversation.selected_embedding_ids or []),
        "full_text_files": len(conversation.selected_file_ids or []),
        "shared_libraries": len(conversation.selected_library_ids or []),
        "enabled_tools": enabled_tools,
        "connected_services": [
            server.name for server in conversation.selected_mcp_servers.all()
        ],
        "max_tokens": conversation.max_tokens,
        "last_error": conversation.last_error,
        "waiting_for_the_user": _waiting(conversation),
        "message_count": Message.active_objects.filter(
            conversation=conversation
        ).count(),
        "created_at": conversation.created_at.isoformat(),
    }


def _waiting(conversation) -> Dict[str, Any]:
    """What the chat cannot go on without: tools to approve, a next step to run."""
    asked = MessageToolCall.objects.filter(
        message__conversation=conversation, status=ToolCallStatus.AWAITING_CONFIRMATION
    )
    latest = conversation.messages.order_by("-created_at", "-id").first()
    step = latest.next_action if latest else None
    return {
        "tools_to_approve": list(asked.values_list("tool_name", flat=True)),
        "next_step": step["step"] if step else None,
    }


def _latest_reply(conversation) -> Optional[Message]:
    """The newest AI reply that names its model; chats need not pin a model."""
    return (
        Message.active_objects.filter(
            conversation=conversation, sender_type=SenderType.AI_ASSISTANT
        )
        .exclude(llm=None, litellm_model_name=None)
        .select_related("llm")
        .order_by("-created_at")
        .first()
    )


def _line_up(reply: Optional[Message]) -> Optional[Dict[str, Any]]:
    """The models behind a panel or council answer; None for a single model."""
    if reply is None or not reply.deliberation:
        return None
    return {
        "type": reply.deliberation["depth"],
        "models": [seat["modelName"] for seat in reply.deliberation["responders"]],
        "chairman": reply.deliberation["chairman"]["modelName"],
    }


def _project(user, arguments: Dict[str, Any]) -> Dict[str, Any]:
    project = owned_projects(user).filter(pk=arguments["project_id"]).first()
    if project is None:
        return {"success": False, "error": "Project not found."}
    return {
        "success": True,
        "name": project.name,
        "description": project.description,
        "instructions_prompt": project.prompt.title if project.prompt else None,
        "default_model": (
            project.default_litellm_model_name
            or (project.default_model.name if project.default_model else None)
        ),
        "files": project.files.count(),
        "folders": project.folders.count(),
        "libraries": project.libraries.count(),
        "conversations": project.conversation_count,
    }


ACCOUNT_TOOLS: Dict[str, AccountTool] = {
    tool.name: tool
    for tool in (
        AccountTool(schemas.GET_ACCOUNT_OVERVIEW_TOOL, _account_overview),
        AccountTool(schemas.LIST_MY_FILES_TOOL, _list_files),
        AccountTool(schemas.GET_CONVERSATION_TOOL, _conversation),
        AccountTool(schemas.GET_PROJECT_TOOL, _project),
        AccountTool(schemas.LIST_MY_PROJECTS_TOOL, _list_projects),
        AccountTool(schemas.LIST_MY_CONVERSATIONS_TOOL, _list_conversations),
        AccountTool(schemas.LIST_MY_MODELS_TOOL, list_my_models),
        AccountTool(schemas.SEARCH_MY_PROMPTS_TOOL, search_my_prompts),
        AccountTool(schemas.LIST_MY_GRAPHS_TOOL, list_my_graphs, ENABLE_RAG),
        AccountTool(schemas.LIST_MY_WORKFLOWS_TOOL, list_my_workflows),
        AccountTool(schemas.LIST_MY_RESEARCH_TOOL, list_my_research, ENABLE_RESEARCH),
        AccountTool(schemas.LIST_MY_CONNECTIONS_TOOL, list_my_connections, ENABLE_MCP),
        AccountTool(schemas.GET_USAGE_BREAKDOWN_TOOL, get_usage_breakdown),
        AccountTool(schemas.LIST_SUGGESTIONS_TOOL, account_suggestions),
        # These two make a card that waits for the user.
        AccountTool(schemas.PROPOSE_CHANGES_TOOL, propose_changes),
        AccountTool(schemas.RUN_ACTION_TOOL, run_action),
        AccountTool(schemas.SEARCH_ACTIONS_TOOL, _search_actions),
        AccountTool(schemas.START_PAGE_TOUR_TOOL, _show),
        AccountTool(schemas.OFFER_NEXT_STEPS_TOOL, _show),
    )
}
