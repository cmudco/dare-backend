from django.db import models
from django.utils.translation import gettext_lazy as _

from feature_flags.constants import ENABLE_MCP, ENABLE_RAG, ENABLE_RESEARCH

APP_NAME = "assistant"

SOCKET_NAMESPACE = "/assistant"
SOCKET_EVENT = "assistant"

MESSAGE_MAX_LENGTH = 4000
PAGE_PATH_MAX_LENGTH = 512
# Prior thread messages replayed to the model each turn.
HISTORY_MESSAGES = 20
# Messages a thread returns to the client when it is opened.
THREAD_PAYLOAD_MESSAGES = 100
# Past conversations listed in the history menu, newest first.
THREAD_HISTORY_LIMIT = 50
THREAD_TITLE_LENGTH = 80
MAX_OUTPUT_TOKENS = 4000
DOCS_SEARCH_TOP_K = 6
# After either cap the model must answer with what it has found.
MAX_TOOL_ROUNDS = 6
MAX_TOOL_CALLS = 12
LIST_FILES_DEFAULT_LIMIT = 20
LIST_FILES_MAX_LIMIT = 100
# Enough of a file to tell what it is about.
FILE_START_CHARS = 250
LIST_CONVERSATIONS_DEFAULT_LIMIT = 30
LIST_CONVERSATIONS_MAX_LIMIT = 100
# Graphs, workflows and research projects returned by their tools.
LIST_FEATURE_LIMIT = 50
FEATURE_ERROR_LENGTH = 300
# Models named in get_usage_breakdown; its totals cover every model.
USAGE_TOP_MODELS = 10
PLAN_MAX_ACTIONS = 25
PLAN_MAX_ITEMS = 100
PLAN_NAME_MAX_LENGTH = 255
SUMMARY_MAX_LENGTH = 500
MAX_NEXT_STEPS = 3
NEXT_STEP_MAX_LENGTH = 90
NEXT_STEP_OUTCOME_MAX_LENGTH = 200
# The latest cards of a thread the model is reminded of, and what each made.
CARDS_REMEMBERED = 10
CARD_RESULT_LENGTH = 200
AGENT_DESCRIPTION_MAX_LENGTH = 1000
AGENT_MAX_MODEL_OPTIONS = 3
# One sentence on why a model, or web search, suits the user's task.
AGENT_REASON_MAX_LENGTH = 300
# search_my_prompts: best matches returned, and the preview of each prompt.
PROMPT_SEARCH_RESULTS = 5
PROMPT_PREVIEW_LENGTH = 300
# The Max Tokens slider's range (dare-frontend src/config/modelConfig.ts).
MIN_REPLY_TOKENS = 256
MAX_REPLY_TOKENS = 65_536

SEARCH_PLATFORM_DOCS = "search_platform_docs"
GET_ACCOUNT_OVERVIEW = "get_account_overview"
LIST_MY_FILES = "list_my_files"
GET_CONVERSATION = "get_conversation"
GET_PROJECT = "get_project"
LIST_MY_PROJECTS = "list_my_projects"
LIST_MY_CONVERSATIONS = "list_my_conversations"
LIST_MY_MODELS = "list_my_models"
SEARCH_MY_PROMPTS = "search_my_prompts"
LIST_MY_GRAPHS = "list_my_graphs"
LIST_MY_WORKFLOWS = "list_my_workflows"
LIST_MY_RESEARCH = "list_my_research"
LIST_MY_CONNECTIONS = "list_my_connections"
GET_USAGE_BREAKDOWN = "get_usage_breakdown"
LIST_SUGGESTIONS = "list_suggestions"
PROPOSE_CHANGES = "propose_changes"
SEARCH_ACTIONS = "search_actions"
RUN_ACTION = "run_action"
START_PAGE_TOUR = "start_page_tour"
OFFER_NEXT_STEPS = "offer_next_steps"

# Page keys (see domain/page_context.PAGES) the client has a guided tour for.
TOUR_PAGES = (
    "dashboard",
    "conversation",
    "projects",
    "files",
    "knowledge_graphs",
    "prompts",
    "workflows",
    "agents",
    "research",
    "memory",
    "mcp",
    "billing",
    "group_wallet",
    "settings",
    "help",
)

# Tools over the requesting user's own data; ToolExecutionService routes them
# to the assistant executor with the authenticated user. None of them changes
# anything: propose_changes and run_action record a card, which the user applies.
# The tour and next step tools only tell the client what to show.
ACCOUNT_TOOLS = frozenset(
    {
        GET_ACCOUNT_OVERVIEW,
        LIST_MY_FILES,
        LIST_MY_PROJECTS,
        LIST_MY_CONVERSATIONS,
        LIST_MY_MODELS,
        SEARCH_MY_PROMPTS,
        GET_CONVERSATION,
        GET_PROJECT,
        LIST_MY_GRAPHS,
        LIST_MY_WORKFLOWS,
        LIST_MY_RESEARCH,
        LIST_MY_CONNECTIONS,
        GET_USAGE_BREAKDOWN,
        LIST_SUGGESTIONS,
        PROPOSE_CHANGES,
        SEARCH_ACTIONS,
        RUN_ACTION,
        START_PAGE_TOUR,
        OFFER_NEXT_STEPS,
    }
)

# Suggestions a page may show at once, the important ones first.
MAX_SUGGESTIONS = 3
SUGGESTION_SUBJECT_MAX_LENGTH = 120
# Failures and repeated work older than this are no longer worth raising.
SUGGESTION_RECENT_DAYS = 14
# Tokens sent with every message from which a chat is worth making cheaper.
HEAVY_PROMPT_TOKENS = 20_000
# One answer could be the only question the user had about a document.
HEAVY_PROMPT_MIN_REPLIES = 2
LONG_CHAT_MESSAGES = 30
REPEATED_SETUP_CHATS = 3
UNSORTED_FILES = 10
UNSORTED_CHATS = 15
# How long an answer keeps the same suggestion away; turning its kind off lasts.
SUGGESTION_REST_DAYS = 30
# Suggestions the list_suggestions tool returns.
MAX_ACCOUNT_SUGGESTIONS = 10
# Accounts with fewer chats than this are offered each page's tour.
NEW_ACCOUNT_CHATS = 3

# Tools offered only to users who have the feature turned on.
FEATURE_FLAG_BY_TOOL = {
    LIST_MY_GRAPHS: ENABLE_RAG,
    LIST_MY_RESEARCH: ENABLE_RESEARCH,
    LIST_MY_CONNECTIONS: ENABLE_MCP,
}


class AssistantRole(models.TextChoices):
    USER = "user", _("User")
    ASSISTANT = "assistant", _("Assistant")


class AssistantMessageStatus(models.TextChoices):
    STREAMING = "streaming", _("Streaming")
    COMPLETED = "completed", _("Completed")
    STOPPED = "stopped", _("Stopped by the user")
    FAILED = "failed", _("Failed")


class ProposalStatus(models.TextChoices):
    PENDING = "pending", _("Waiting for the user")
    PARTIALLY_APPLIED = "partially_applied", _("Some changes applied")
    APPLIED = "applied", _("Applied")
    DISCARDED = "discarded", _("Discarded")


class ProposalActionStatus(models.TextChoices):
    PENDING = "pending", _("Not applied")
    APPLIED = "applied", _("Applied")


class ProposalActionType(models.TextChoices):
    """One change the assistant can propose; each can be applied and undone."""

    ADD_TO_FOLDER = "add_to_folder", _("Add files to a folder")
    REMOVE_FROM_FOLDER = "remove_from_folder", _("Remove files from a folder")
    ADD_TAG = "add_tag", _("Tag files")
    REMOVE_TAG = "remove_tag", _("Remove a tag from files")
    DELETE_FILES = "delete_files", _("Delete files")
    CREATE_PROJECT = "create_project", _("Create a project")
    ADD_TO_PROJECT = "add_to_project", _("Add files or chats to a project")
    REMOVE_FROM_PROJECT = "remove_from_project", _(
        "Remove files or chats from a project"
    )
    DELETE_PROJECT = "delete_project", _("Delete a project")
    DELETE_CONVERSATIONS = "delete_conversations", _("Delete chats")
    ADD_GRAPH_TO_CHATS = "add_graph_to_chats", _("Use a knowledge graph in chats")
    REMOVE_GRAPH_FROM_CHATS = "remove_graph_from_chats", _(
        "Stop using a knowledge graph in chats"
    )
    SEARCH_FILES_IN_CHATS = "search_files_in_chats", _(
        "Search chats' sources instead of reading them in full"
    )
    CREATE_AGENT = "create_agent", _("Create an agent")
    SET_MAX_TOKENS = "set_max_tokens", _("Change how long replies in chats can be")
    REPROCESS_FILES = "reprocess_files", _("Read files again")
    RUN_ACTION = "run_action", _("Run an action of the DARE MCP")


# What propose_changes may plan; an action of the DARE MCP comes from run_action.
PLANNED_TYPES = tuple(
    kind for kind in ProposalActionType.values if kind != ProposalActionType.RUN_ACTION
)


class SuggestionKind(models.TextChoices):
    """What Ask DARE can notice; users turn each kind off by its label."""

    HEAVY_SOURCES = "heavy_sources", _("Documents that use many tokens")
    LONG_CHAT = "long_chat", _("Chats that have grown long")
    GRAPH_FITS_CHAT = "graph_fits_chat", _("A knowledge graph that fits a chat")
    REPEATED_SETUP = "repeated_setup", _("Sources picked again and again")
    FILES_FAILED = "files_failed", _("Files that could not be processed")
    FILES_UNSORTED = "files_unsorted", _("Files without a folder or tag")
    CHATS_UNSORTED = "chats_unsorted", _("Chats without a project")
    GRAPH_FAILED = "graph_failed", _("A knowledge graph that failed")
    GRAPH_AWAITS_APPROVAL = "graph_awaits_approval", _(
        "A knowledge graph waiting for approval"
    )
    GRAPH_OUTDATED = "graph_outdated", _("A knowledge graph with unread documents")
    RESEARCH_TO_REVIEW = "research_to_review", _("Research waiting for review")
    WORKFLOW_FAILED = "workflow_failed", _("A workflow run that failed")
    WALLET_LOW = "wallet_low", _("A low wallet balance")
    PAGE_TOUR = "page_tour", _("Page tours")


class SuggestionLevel(models.TextChoices):
    """Important suggestions may open as a card; tips only light the dot."""

    IMPORTANT = "important", _("Important")
    TIP = "tip", _("Tip")


class SuggestionActionType(models.TextChoices):
    ASK = "ask", _("Ask DARE a question")
    OPEN = "open", _("Open a page")
    TOUR = "tour", _("Start a page tour")
    PREPARE = "prepare", _("Prepare the change")


class SuggestionAnswer(models.TextChoices):
    ACCEPTED = "accepted", _("Accepted")
    DISMISSED = "dismissed", _("Dismissed")
    MUTED = "muted", _("Turned off")
