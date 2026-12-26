"""Tells a user that a connected service no longer accepts their sign-in."""

from django.utils.translation import gettext as _

from mcp.models import UserMCPConnection
from notifications.constants import NotificationCategory
from notifications.services import notify

INTEGRATIONS_PATH = "/settings/integrations"


def announce_signed_out(connection: UserMCPConnection) -> None:
    """Said once per sign-in: every later message would find the same thing."""
    notify(
        connection.user_id,
        title=_("{service} signed you out").format(service=connection.server.name),
        message=_("Chats can't use it until you connect it again."),
        category=NotificationCategory.WARNING,
        path=INTEGRATIONS_PATH,
        # Only connecting again saves the row; using it does not.
        key=f"service:{connection.pk}:{connection.updated_at.isoformat()}",
    )
