"""The one way DARE tells a user that something happened to their work."""

from functools import reduce, wraps
from operator import or_
from typing import Callable, Iterable
from uuid import uuid4

from django.db import transaction
from django.db.models import Q, QuerySet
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
    action_label: str = "",
    project_id: int | None = None,
) -> None:
    """Add news to the user's bell and show it in every tab they have open.

    ``key`` names the exact occurrence. Later news with the same key replaces what
    was said, and saying the same thing again does nothing, so callers need not
    know whether they already told the user. ``action_label`` names the step that
    only the user can take at ``path``; the news then stays up until they do.
    """
    news = {
        **_told(title, message, category, path),
        "action_label": action_label,
        "project_id": project_id,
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
        push(notification)


def notify_all(
    user_ids: Iterable[int], *, title: str, message: str, category: str, path: str
) -> None:
    """The same news for many people."""
    news = _told(title, message, category, path)
    for notification in Notification.objects.bulk_create(
        Notification(user_id=user_id, **news) for user_id in user_ids
    ):
        push(notification)


def _told(title: str, message: str, category: str, path: str) -> dict:
    return {
        "title": title[:255],
        "message": message,
        "category": category,
        "action_type": NotificationAction.NAVIGATE if path else NotificationAction.NONE,
        "action_url": path or None,
    }


def notify_problem(
    user_id: int,
    title: str,
    *,
    path: str,
    key: str = "",
    project_id: int | None = None,
) -> None:
    """Say what went wrong; why, and what to do about it, is for Ask DARE."""
    notify(
        user_id,
        title=title,
        message=_("Want me to look into it?"),
        category=NotificationCategory.WARNING,
        path=path,
        key=key,
        project_id=project_id,
    )


def waiting_for(user) -> QuerySet[Notification]:
    """The news with a step only the user can take, newest first."""
    return (
        Notification.objects.filter(
            user=user, status=NotificationStatus.UNREAD, is_deleted=False
        )
        .exclude(action_label="")
        .order_by("-created_at")
    )


def mark_read(user, notification: Notification) -> None:
    """The user has read or dealt with it, in every tab they have open."""
    notification.mark_as_read_for_user(user)
    if notification.user_id is not None:
        push(notification)


def occurrence(name: str) -> str:
    """A key for something that can happen again; ``settle`` ends them all by name."""
    return f"{name}:{uuid4().hex}"


def settle(user_id: int, *names: str) -> None:
    """What these asked of the user is done or no longer possible: stop asking."""
    asked = reduce(or_, (Q(key__startswith=f"{name}:") for name in names), Q(pk__in=[]))
    for news in Notification.objects.filter(
        asked, user_id=user_id, status=NotificationStatus.UNREAD
    ):
        news.mark_as_read()
        push(news)


def announce(tell: Callable, *args, **kwargs) -> None:
    """Tell the user from the middle of other work, which goes on if that fails."""

    # Not a partial: Django names the function when it logs what went wrong.
    @wraps(tell)
    def run() -> None:
        tell(*args, **kwargs)

    transaction.on_commit(run, robust=True)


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


def push(notification: Notification) -> None:
    """Show it in every tab its user has open, once it is saved, unless they cleared
    it from their list."""
    if not notification.is_deleted:
        announce(_emit, notification)


def _emit(notification: Notification) -> None:
    publish(
        SOCKET_EVENT,
        camelize_payload(NotificationListSerializer(notification).data),
        room=f"user_{notification.user_id}",
    )
