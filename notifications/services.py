"""The one way DARE tells a user that something happened to their work."""

from functools import partial

from django.db import transaction
from django.utils import timezone
from django.utils.translation import gettext as _

from common.casing import camelize_payload
from conversations.socket_server import publish
from notifications.api.serializers import NotificationListSerializer
from notifications.constants import (
    NotificationAction,
    NotificationCategory,
    NotificationStatus,
)
from notifications.models import Notification

SOCKET_EVENT = "notification"


def notify(
    user_id: int,
    *,
    title: str,
    message: str,
    category: str,
    path: str = "",
    key: str = "",
    progress: int | None = None,
) -> None:
    """Add news to the user's bell and show it in every tab they have open.

    ``key`` names the exact occurrence. Later news with the same key replaces what
    was said, and saying the same thing again does nothing, so callers need not
    know whether they already told the user.
    """
    news = {
        "title": title[:255],
        "message": message,
        "category": category,
        "action_type": NotificationAction.NAVIGATE if path else NotificationAction.NONE,
        "action_url": path or None,
        "progress": progress,
        # Work under way is worth showing, not worth counting as unread.
        "status": (
            NotificationStatus.UNREAD if progress is None else NotificationStatus.READ
        ),
    }
    with transaction.atomic():
        if not key:
            notification = Notification.objects.create(user_id=user_id, **news)
        else:
            (
                notification,
                created,
            ) = Notification.objects.select_for_update().get_or_create(
                user_id=user_id, key=key, defaults=news
            )
            if not created and not _replace(notification, news):
                return
        transaction.on_commit(partial(_push, notification), robust=True)


def notify_problem(user_id: int, title: str, *, path: str, key: str = "") -> None:
    """Say what went wrong; why, and what to do about it, is for Ask DARE."""
    notify(
        user_id,
        title=title,
        message=_("Ask DARE can tell you why and what to do next."),
        category=NotificationCategory.WARNING,
        path=path,
        key=key,
    )


def _replace(notification: Notification, news: dict) -> bool:
    """Write the later news over the earlier; False when it says the same."""
    said = {name: value for name, value in news.items() if name != "status"}
    if all(getattr(notification, name) == value for name, value in said.items()):
        return False
    news = {**news, "read_at": None, "created_at": timezone.now()}
    if news["progress"] is None:
        # The result is news even when the user cleared the job from their list.
        news["is_deleted"] = False
    for name, value in news.items():
        setattr(notification, name, value)
    notification.save(update_fields=[*news, "updated_at"])
    return True


def _push(notification: Notification) -> None:
    publish(
        SOCKET_EVENT,
        camelize_payload(NotificationListSerializer(notification).data),
        room=f"user_{notification.user_id}",
    )
