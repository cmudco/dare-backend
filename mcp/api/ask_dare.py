"""What Ask DARE is told about connected services beyond their API."""

from feature_flags.constants import ENABLE_MCP
from mcp.domain.ask_dare import Note

SERVICES = {
    "list": Note(
        name="browse_services",
        does="Outside services DARE can connect to. The user connects one themselves "
        "in Settings, because it needs their sign-in.",
        words="integrations mcp connect available",
        shows=("name", "slug", "description"),
        flag=ENABLE_MCP,
    ),
}

SERVICE_CALLS = {
    "list": Note(
        does="The latest calls chats made to connected services, and why one failed.",
        words="integrations mcp history errors activity",
        shows=("server_name", "tool_name", "status", "error_message", "created_at"),
        flag=ENABLE_MCP,
    ),
}
