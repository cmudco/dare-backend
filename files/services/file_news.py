"""Tells a user how the files they added or reprocessed turned out."""

from decimal import Decimal
from typing import Sequence

from django.db import transaction
from django.db.models import Q
from django.utils.translation import gettext as _
from django.utils.translation import ngettext

from files.constants import DocumentOcrStatus, FileStatus
from files.models import DocumentOcrRequest, File
from notifications.constants import NotificationCategory
from notifications.services import notify, notify_problem, occurrence, settle
from projects.services.project_service import project_holding
from users.models import User

FILES_PATH = "/files"
SCANS = "scans"
PROBLEMS = "files-failed"
_WENT_WRONG = Q(status__in=(FileStatus.FAILED, FileStatus.NEEDS_OCR)) | Q(
    error_message__gt=""
)
_WAITS_FOR_APPROVAL = Q(ocr_request__status=DocumentOcrStatus.AWAITING_APPROVAL)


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
        files_move_on(user_id)
        requests = {
            request.file_id: request
            for request in DocumentOcrRequest.objects.filter(
                file__in=files, status=DocumentOcrStatus.AWAITING_APPROVAL
            )
        }
        if requests:
            scans = [file for file in files if file.pk in requests]
            _ask_about_scans(user_id, scans, list(requests.values()))
        read = [file for file in files if file.pk not in requests]
        if read:
            _announce_read(user_id, read)


def _project_of(user_id: int, files: Sequence[File]) -> int | None:
    return project_holding(user_id, "files", [file.pk for file in files])


def _ask_about_scans(
    user_id: int, scans: Sequence[File], requests: Sequence[DocumentOcrRequest]
) -> None:
    """A scan waits until the user agrees to what reading its pages costs."""
    pages = sum(request.detected_pages for request in requests)
    cost = sum(
        request.detected_pages * request.estimated_cost_per_page for request in requests
    )
    message = ngettext(
        "It has {pages} page that a vision model has to read first.",
        "{pages} pages have to be read by a vision model first.",
        pages,
    ).format(pages=pages)
    if cost:
        message += " " + _("That costs about ${cost}.").format(
            cost=f"{max(cost, Decimal('0.01')):.2f}"
        )
    notify(
        user_id,
        title=(
            _("“{name}” is a scan").format(name=scans[0].name)
            if len(scans) == 1
            else _("{count} of your files are scans").format(count=len(scans))
        ),
        message=message,
        category=NotificationCategory.INFO,
        path=FILES_PATH,
        action_label=_("Review cost"),
        key=occurrence(SCANS),
        project_id=_project_of(user_id, scans),
    )


def files_move_on(user_id: int) -> None:
    """Files were read, approved or deleted: once none of a kind is left, DARE stops
    asking about it."""
    files = File.active_objects.filter(user_id=user_id)
    if not files.filter(_WAITS_FOR_APPROVAL).exists():
        settle(user_id, SCANS)
    if not files.filter(_WENT_WRONG).exclude(_WAITS_FOR_APPROVAL).exists():
        settle(user_id, PROBLEMS)


def _announce_read(user_id: int, files: Sequence[File]) -> None:
    project_id = _project_of(user_id, files)
    problems = File.active_objects.filter(
        _WENT_WRONG, pk__in=[file.pk for file in files]
    ).only("name")
    if problems:
        title = (
            _("“{name}” isn't ready").format(name=problems[0].name)
            if len(files) == 1
            else _("{problems} of {total} files aren't ready").format(
                problems=len(problems), total=len(files)
            )
        )
        notify_problem(
            user_id,
            title,
            path=FILES_PATH,
            key=occurrence(PROBLEMS),
            project_id=project_id,
        )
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
        project_id=project_id,
    )
