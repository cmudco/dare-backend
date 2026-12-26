"""Tells a user that a connected service signed them out or cannot be reached."""

from django.utils import timezone
from django.utils.translation import gettext as _

from mcp.models import UserMCPConnection
from notifications.constants import NotificationCategory
from notifications.services import notify, settle

INTEGRATIONS_PATH = "/settings/integrations"


def _name(connection: UserMCPConnection) -> str:
    return f"service:{connection.pk}"


def announce_signed_out(connection: UserMCPConnection) -> None:
    """Said once per sign-in: every later message would find the same thing."""
    notify(
        connection.user_id,
        title=_("{service} signed you out").format(service=connection.server.name),
        message=_("Chats can't use it until you connect it again."),
        category=NotificationCategory.WARNING,
        path=INTEGRATIONS_PATH,
        action_label=_("Connect again"),
        # Only connecting again saves the row; using it does not.
        key=f"{_name(connection)}:{connection.updated_at.isoformat()}",
    )


def announce_unreachable(connection: UserMCPConnection) -> None:
    """An answer had to go on without the service. Said once a day: while it is
    down, every message finds the same thing."""
    notify(
        connection.user_id,
        title=_("{service} didn't answer").format(service=connection.server.name),
        message=_(
            "Your reply went on without it. Ask again in a few minutes, or check "
            "the connection."
        ),
        category=NotificationCategory.WARNING,
        path=INTEGRATIONS_PATH,
        action_label=_("Check it"),
        key=f"{_name(connection)}:down:{timezone.localdate().isoformat()}",
    )


def connection_changed(connection: UserMCPConnection) -> None:
    """The user connected it again, or took it away."""
    settle(connection.user_id, _name(connection))
