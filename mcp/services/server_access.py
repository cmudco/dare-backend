"""
Who may see and use an MCP server.

A server someone adds in the app stays pending, shown only to them, until a
reviewer approves it; then everyone sees it. Every place that lists, connects to,
selects or runs a server goes through ``visible_servers``, and every place that
uses a saved connection through ``user_connections``: a connection can outlive
its owner's right to the server.
"""

from django.db.models import Q, QuerySet

from common.permissions import IsSupervisorOrAbove
from mcp.constants import MCPServerReview
from mcp.models import MCPServer, UserMCPConnection


def reviews_servers(user) -> bool:
    """Reviewers approve servers others add, and see every server to try it first."""
    return user.is_authenticated and (
        user.is_superuser or user.platform_role in IsSupervisorOrAbove.ALLOWED_ROLES
    )


def visible_servers(user) -> QuerySet[MCPServer]:
    servers = MCPServer.active_objects.all()
    if not user.is_authenticated:
        return servers.none()
    if reviews_servers(user):
        return servers
    return servers.filter(
        Q(review_status=MCPServerReview.APPROVED) | Q(created_by=user)
    )


def user_connections(user) -> QuerySet[UserMCPConnection]:
    """The user's saved connections to servers they may still use."""
    return UserMCPConnection.active_objects.filter(
        user=user, server__in=visible_servers(user)
    ).select_related("server")
