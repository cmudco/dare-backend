from enum import Enum

from django.db import models

APP_NAME = "conversations"


class SenderType(models.IntegerChoices):
    PLAYER = 1, "Player"
    AI_ASSISTANT = 2, "AI Assistant"


class Provider(Enum):
    OPENAI = "openai"
    CLAUDE = "claude"
    GEMINI = "gemini"
    LLAMA = "llama"
    CUSTOM = "custom"

    @classmethod
    def choices(cls):
        return [
            (provider.value, provider.name.replace("_", " ").title())
            for provider in cls
        ]


class ModelTier(models.TextChoices):
    PREMIUM = "premium", "Premium"
    ADVANCED = "advanced", "Advanced"
    FLASH = "flash", "Flash"


class ModelEffort(models.TextChoices):
    LOW = "low", "Low"
    MEDIUM = "medium", "Medium"
    HIGH = "high", "High"
    XHIGH = "xhigh", "Extra High"
    MAX = "max", "Max"


class ModelReasoningLevel(models.TextChoices):
    NONE = "none", "None"
    COST_PREDICTABLE = "cost_predictable", "Cost Predictable"
    COST_UNCONSTRAINED = "cost_unconstrained", "Cost Unconstrained"


class FeedbackType(models.TextChoices):
    LIKE = "like", "Like"
    DISLIKE = "dislike", "Dislike"


class ConversationSource(models.TextChoices):
    DARE = "DARE", "DARE"
    SOCRATIC_BOTS = "SocraticBots", "SocraticBots"


# Reflective interviews need earlier answers throughout the session; zero
# selects every prior message in the shared history loader.
SOCRATIC_HISTORY_LIMIT = 0


class RagMode(models.TextChoices):
    NAIVE = "naive", "Naive RAG"
    ADVANCED = "advanced", "Advanced RAG"
    AGENTIC = "agentic", "Agentic RAG"
    GRAPH = "graph", "Graph RAG"


class ArtifactType(models.TextChoices):
    """Types of artifacts that can be generated."""

    DOCUMENT = "document", "Document"
    CODE = "code", "Code"
    DIAGRAM = "diagram", "Diagram"
    CHART = "chart", "Chart"
    REACT = "react", "React Component"
    DOCX = "docx", "Word Document"
    PPTX = "pptx", "PowerPoint Presentation"
    PDF = "pdf", "PDF Document"
    HTML = "html", "HTML Page"
    SVG = "svg", "SVG Image"


class ArtifactStatus(models.TextChoices):
    """Status of artifact generation."""

    PLANNING = "planning", "Planning"
    GENERATING = "generating", "Generating"
    PAUSED = "paused", "Paused"
    COMPLETED = "completed", "Completed"
    ERROR = "error", "Error"


class ArtifactAction(models.TextChoices):
    """
    Action type for artifact generation/modification.
    Used by frontend to indicate user intent.
    """

    AUTO = "auto", "Auto Detect"
    CREATE = "create", "Create New"
    MODIFY = "modify", "Modify Existing"


class ToolCallStatus(models.TextChoices):
    """Status of a tool call execution."""

    PENDING = "pending", "Pending"
    AWAITING_CONFIRMATION = "awaiting_confirmation", "Awaiting Confirmation"
    EXECUTING = "executing", "Executing"
    COMPLETED = "completed", "Completed"
    FAILED = "failed", "Failed"
    CANCELLED = "cancelled", "Cancelled"


# A call in one of these has no result yet.
OPEN_TOOL_CALLS = (
    ToolCallStatus.AWAITING_CONFIRMATION,
    ToolCallStatus.PENDING,
    ToolCallStatus.EXECUTING,
)


class ToolApprovalDecision(models.TextChoices):
    """The user's answer to a tool call that waits for them."""

    APPROVE = "approve", "Approve"
    APPROVE_IN_CHAT = "approve_in_chat", "Always approve in this chat"
    SKIP = "skip", "Skip"


# Longer tool results are searched in later turns instead of being replayed.
TOOL_RESULT_HISTORY_MAX_CHARS = 2000
SEARCH_TOOL_RESULTS = "search_tool_results"
# A service can answer a failed call with a whole error page.
MAX_TOOL_ERROR_CHARS = 2000


class ToolCallOrigin(models.TextChoices):
    """Execution origin for a tool call."""

    DARE = "dare", "DARE"
    MCP = "mcp", "MCP"
    PROVIDER = "provider", "Provider"


class ProviderTool(models.TextChoices):
    """What a model's provider runs by itself, where DARE cannot stop it to ask. In
    Manual mode the model must ask for one before it gets it, unless the user turned
    it on for the chat."""

    WEB_SEARCH = "web_search", "Web Search"
    WEB_FETCH = "web_fetch", "Web Fetch"
    CODE_SANDBOX = "code_sandbox", "Code sandbox"

    @property
    def turn_key(self) -> str:
        """The turn payload's switch for this tool."""
        return f"{self.value}_enabled"


class NextActionKind(models.TextChoices):
    """What a reply leaves for the user to do with one click."""

    NEXT_STEP = "next_step", "Take the next step"
    CARRY_ON = "carry_on", "Carry on after the tool limit"


# Longest next step shown on a reply; the model is asked for 15 words.
MAX_NEXT_STEP_CHARS = 300

# Default message sender names
DEFAULT_AI_SENDER_NAME = "AI Assistant"
DEFAULT_ANONYMOUS_USER_NAME = "Anonymous User"
DEFAULT_CONVERSATION_TITLE = "New Chat"

# Tool loop: maximum tool-execution rounds per turn. The call after the
# final round may not call tools, forcing a text answer.
MAX_TOOL_ROUNDS = 5

# A call waiting for approval holds its turn open; past this it counts as a no.
TOOL_APPROVAL_TIMEOUT_SECONDS = 30 * 60
TOOL_APPROVAL_POLL_SECONDS = 0.5

# Default LLM configuration values
DEFAULT_TEMPERATURE = 0.7
DEFAULT_MAX_TOKENS = 8000
DEFAULT_MAX_CONTEXT_SNIPPETS = 4
DEFAULT_DOCUMENT_SIMILARITY_THRESHOLD = 0.5
DEFAULT_HISTORY_LIMIT = 20

# Input window for models without a seeded value and for gateway models.
DEFAULT_MAX_INPUT_TOKENS = 200_000

# Default learning progress tracking prompt (for Socratic platform)
DEFAULT_TRACKING_PROMPT = """You are an AI tutor designed to assess student learning progress. Based on the conversation history and learning goals provided, evaluate the student's understanding and provide constructive feedback.

Please analyze:
1. What concepts the student has grasped well
2. Areas where they need improvement
3. Specific misconceptions or gaps in understanding
4. Recommendations for next steps in their learning journey

Provide your assessment in a clear, encouraging format that helps track their progress toward the learning goals."""

# Artifact configuration defaults
DEFAULT_ARTIFACT_SECTIONS_PER_ITERATION = 3
DEFAULT_ARTIFACT_MAX_ITERATIONS = 5


# Error codes and messages
class ErrorCode:
    """Standard error codes for WebSocket responses."""

    # JSON/Data errors
    INVALID_JSON = "invalid_json"
    MISSING_DATA = "missing_data"
    VALIDATION_ERROR = "validation_error"

    # Conversation/Message errors
    INVALID_CONVERSATION = "invalid_conversation"
    INVALID_MESSAGE = "invalid_message"
    INVALID_EDIT = "invalid_edit"
    REPLY_RUNNING = "reply_running"
    NO_USER_MESSAGE = "no_user_message"

    # Billing/Credit errors
    INSUFFICIENT_CREDITS = "insufficient_credits"
    INSUFFICIENT_BALANCE = "insufficient_balance"
    SPEND_LIMIT_REACHED = "spend_limit_reached"
    BOT_MODEL_UNAVAILABLE = "bot_model_unavailable"
    PROVIDER_NOT_CONFIGURED = "provider_not_configured"

    # Processing errors
    PROCESSING_ERROR = "processing_error"
    AI_RESPONSE_ERROR = "ai_response_error"
    STREAM_ERROR = "stream_error"
    REGENERATE_ERROR = "regenerate_error"
    EDIT_ERROR = "edit_error"
    FINALIZE_ERROR = "finalize_error"

    # Artifact errors
    ARTIFACT_ERROR = "artifact_error"
    ARTIFACT_NOT_FOUND = "artifact_not_found"
    ARTIFACT_ALREADY_COMPLETE = "artifact_already_complete"


# An answer that ran and failed; a refused send has its own alert in the chat.
ANSWER_ERROR_CODES = frozenset({ErrorCode.AI_RESPONSE_ERROR, ErrorCode.STREAM_ERROR})


class ErrorMessage:
    """Standard error messages for WebSocket responses."""

    # JSON/Data errors
    INVALID_JSON = "Invalid JSON format"
    MISSING_DATA = "Missing required data"
    MISSING_MESSAGE_ID = "Missing message_id"
    MISSING_MESSAGE_CONTENT = "Missing message_id or message content"

    # Conversation/Message errors
    INVALID_CONVERSATION = "Invalid conversation_id"
    INVALID_MESSAGE = "AI message not found"
    REPLY_RUNNING = "This answer is still being written. Stop it first."
    INVALID_EDIT = "Only your latest message can be edited. Reload the chat to see it."
    NO_USER_MESSAGE = "No preceding user message found"

    # Billing/Credit errors
    INSUFFICIENT_CREDITS = "Insufficient wallet balance"
    INSUFFICIENT_BALANCE = "Insufficient wallet balance"

    # Processing errors
    PROCESSING_ERROR = "Failed to process message"
    PROVIDER_NOT_CONFIGURED = (
        "This model's provider is not set up on this server. Choose another model, "
        "or ask an administrator to add its API key."
    )
    BOT_FILES_UNAVAILABLE = (
        "This tutor's documents could not be loaded. Please try again."
    )
    BOT_SETTINGS_UNAVAILABLE = (
        "This tutor's settings could not be loaded. Please try again."
    )
    AI_RESPONSE_ERROR = "Failed to generate AI response"
    STREAM_ERROR = "Failed to stream AI response"
    MODEL_STALLED = "The model stopped responding before it finished."
    EMPTY_RESPONSE = "The model ended its reply without writing anything."
    INTERRUPTED = "The server lost this reply before it finished."
    REGENERATE_ERROR = "Failed to regenerate response"
    EDIT_ERROR = "Failed to edit message"
    FINALIZE_ERROR = "Failed to finalize message"

    # Artifact errors
    ARTIFACT_ERROR = "Failed to generate artifact"
    ARTIFACT_NOT_FOUND = "Artifact not found"
    ARTIFACT_ALREADY_COMPLETE = "Artifact is already complete"
    MISSING_ARTIFACT_ID = "Missing artifact_id"


# ============================================================================
# Conversation Sharing Constants
# ============================================================================

FORK_TITLE_PREFIX = "FORK OF - "
DEFAULT_FORK_TITLE = "Shared Chat"


class SharingErrorCode:
    """Error codes for conversation/workflow sharing API responses."""

    PERMISSION_DENIED = "permission_denied"
    NOT_FOUND = "not_found"
    CANNOT_PUBLISH_FORKED = "cannot_publish_forked"
    FORK_FAILED = "fork_failed"


class SharingErrorMessage:
    """Error messages for conversation/workflow sharing API responses."""

    PERMISSION_DENIED = "Permission denied"
    CONVERSATION_NOT_FOUND = "Conversation not found"
    CONVERSATION_NOT_PUBLISHED = "Conversation not found or not published"
    CANNOT_PUBLISH_FORKED = "Cannot publish forked conversations. Only original conversations can be published."


# Extension-to-Renderer Mapping for unified artifact system
ARTIFACT_RENDERERS = {
    ".json": "chart",  # application/vnd.dare.chart+json
    ".mmd": "mermaid",  # text/mermaid
    ".docx": "docx",
    ".md": "markdown",
    ".py": "code",
    ".js": "code",
    ".ts": "code",
    ".jsx": "react",
    ".tsx": "react",
    ".html": "iframe",
    ".svg": "svg",
    ".pptx": "pptx",
}

# Content type mappings for artifacts
ARTIFACT_CONTENT_TYPES = {
    "chart": "application/vnd.dare.chart+json",
    "diagram": "text/mermaid",
    "docx": "application/vnd.dare.docx+json",
    "pptx": "application/vnd.dare.pptx+json",
    "document": "text/markdown",
    "code": "text/plain",
    "react": "application/vnd.dare.react+jsx",
    "pdf": "application/pdf",
    "html": "text/html",
    "svg": "image/svg+xml",
}

# source_tool for artifacts a user opens from a chat code block.
SNIPPET_ARTIFACT_SOURCE_TOOL = "code_block"

# Fenced-code language -> (artifact type, file extension).
SNIPPET_ARTIFACT_LANGUAGES = {
    "jsx": (ArtifactType.REACT, "jsx"),
    "tsx": (ArtifactType.REACT, "tsx"),
    "html": (ArtifactType.HTML, "html"),
    "svg": (ArtifactType.SVG, "svg"),
    "mermaid": (ArtifactType.DIAGRAM, "mmd"),
    "python": (ArtifactType.CODE, "py"),
    "py": (ArtifactType.CODE, "py"),
    "javascript": (ArtifactType.CODE, "js"),
    "js": (ArtifactType.CODE, "js"),
    "typescript": (ArtifactType.CODE, "ts"),
    "ts": (ArtifactType.CODE, "ts"),
    "java": (ArtifactType.CODE, "java"),
    "c": (ArtifactType.CODE, "c"),
    "cpp": (ArtifactType.CODE, "cpp"),
    "csharp": (ArtifactType.CODE, "cs"),
    "go": (ArtifactType.CODE, "go"),
    "rust": (ArtifactType.CODE, "rs"),
    "ruby": (ArtifactType.CODE, "rb"),
    "php": (ArtifactType.CODE, "php"),
    "sql": (ArtifactType.CODE, "sql"),
    "css": (ArtifactType.CODE, "css"),
    "bash": (ArtifactType.CODE, "sh"),
    "shell": (ArtifactType.CODE, "sh"),
    "r": (ArtifactType.CODE, "r"),
    "json": (ArtifactType.CODE, "json"),
    "yaml": (ArtifactType.CODE, "yaml"),
}
