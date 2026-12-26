"""Tells a user how the files they added or reprocessed turned out."""

from typing import Sequence

from django.db import transaction
from django.utils.translation import gettext as _
from django.utils.translation import ngettext

from files.constants import FileStatus
from files.models import File
from notifications.constants import NotificationCategory
from notifications.services import notify, notify_problem
from users.models import User

FILES_PATH = "/files"


def announce_file_results(user_id: int) -> None:
    """One message for all of a user's files, sent when none is still being read."""
    with transaction.atomic():
        # Workers that finish together take turns, so exactly one sees the last file.
        User.objects.select_for_update(no_key=True).get(pk=user_id)
        awaited = File.active_objects.filter(user_id=user_id, owner_awaits_result=True)
        if awaited.filter(status=FileStatus.PROCESSING).exists():
            return
        files = list(awaited.order_by("id").only("name", "status", "error_message"))
        if not files:
            return
        File.active_objects.filter(pk__in=[file.pk for file in files]).update(
            owner_awaits_result=False
        )
        _announce(user_id, files)


def _announce(user_id: int, files: Sequence[File]) -> None:
    problems = [
        file
        for file in files
        if file.status != FileStatus.PROCESSED or file.error_message
    ]
    if problems:
        title = (
            _("“{name}” isn't ready").format(name=problems[0].name)
            if len(files) == 1
            else _("{problems} of {total} files aren't ready").format(
                problems=len(problems), total=len(files)
            )
        )
        notify_problem(user_id, title, path=FILES_PATH)
        return
    notify(
        user_id,
        title=(
            _("“{name}” is ready").format(name=files[0].name)
            if len(files) == 1
            else _("{total} files are ready").format(total=len(files))
        ),
        message=ngettext(
            "You can use it in your chats now.",
            "You can use them in your chats now.",
            len(files),
        ),
        category=NotificationCategory.SUCCESS,
        path=FILES_PATH,
    )
