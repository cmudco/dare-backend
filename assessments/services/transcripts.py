"""What students wrote inside an assessment, for the instructor to read."""

import csv
from typing import IO, Optional

from django.db.models import Count, Max, Prefetch, Q, QuerySet
from django.utils import timezone
from django.utils.text import slugify

from artifacts.services.artifact_service import standing_versions
from assessments.models import Assessment
from assessments.services.participation import participants
from conversations.constants import SenderType
from conversations.models import Message

EXPORT_COLUMNS = (
    "student_name",
    "student_email",
    "conversation_id",
    "conversation_title",
    "sent_at",
    "role",
    "model",
    "text",
    "made",
    "original_text",
    "is_edited",
    "is_regenerated",
    "is_deleted",
)

ROWS_AT_ONCE = 1000

# A cell starting with one of these runs as a formula when a spreadsheet opens the file.
_FORMULA_LEADS = ("=", "+", "-", "@", "\t", "\r")


def participant_summaries(assessment: Assessment) -> QuerySet:
    """Each participant with how much they chatted inside the assessment."""
    in_assessment = Q(conversations__assessment=assessment)
    return (
        participants(assessment)
        .annotate(
            conversation_count=Count(
                "conversations", filter=in_assessment, distinct=True
            ),
            message_count=Count(
                "conversations__messages",
                filter=in_assessment
                & Q(conversations__messages__sender_type=SenderType.PLAYER),
                distinct=True,
            ),
            last_message_at=Max(
                "conversations__messages__created_at", filter=in_assessment
            ),
        )
        .order_by("email")
    )


def transcript_messages(
    assessment: Assessment, *, student_id: Optional[int] = None
) -> QuerySet:
    """Messages written inside the assessment, in reading order.

    Reads past the soft-delete filter: a chat or message the student deleted
    is still part of what they did.
    """
    messages = Message._base_manager.filter(conversation__assessment=assessment)
    if student_id is not None:
        messages = messages.filter(conversation__user_id=student_id)
    versions = standing_versions().defer("content").order_by("version")
    return (
        messages.select_related("conversation__user", "llm")
        .prefetch_related(Prefetch("artifacts", queryset=versions))
        .order_by("conversation__user__email", "conversation_id", "created_at", "id")
    )


def transcript_row(message: Message) -> dict:
    conversation = message.conversation
    return {
        "student_name": student_label(conversation.user),
        "student_email": conversation.user.email,
        "conversation_id": conversation.conversation_id,
        "conversation_title": conversation.title,
        "sent_at": message.created_at,
        "role": (
            "student" if message.sender_type == SenderType.PLAYER else "assistant"
        ),
        "model": _model_label(message),
        "text": message.message,
        "made": _made_label(message),
        # What an edited or regenerated message said the first time.
        "original_text": message.original_message or "",
        "is_edited": message.is_edited,
        "is_regenerated": message.is_regenerated,
        "is_deleted": message.is_deleted or conversation.is_deleted,
    }


def student_label(user) -> str:
    """The student's full name, or the part of their email before the @."""
    return user.get_full_name() or user.email.split("@")[0]


def export_filename(assessment: Assessment, student=None) -> str:
    """Names the CSV after the exam, the student and the exam date.

    ``transcript-hist-101-midterm-priya-raman-2026-12-08.csv``, or
    ``...-all-students-...`` when every student is in the file.
    """
    who = slugify(student_label(student)) if student else "all-students"
    exam = slugify(assessment.title) or "assessment"
    started = timezone.localdate(assessment.starts_at).isoformat()
    return f"transcript-{exam}-{who}-{started}.csv"


def write_csv(
    assessment: Assessment, target: IO[str], *, student_id: Optional[int] = None
) -> None:
    writer = csv.writer(target)
    writer.writerow(EXPORT_COLUMNS)
    messages = transcript_messages(assessment, student_id=student_id)
    for message in messages.iterator(chunk_size=ROWS_AT_ONCE):
        row = transcript_row(message)
        row["sent_at"] = row["sent_at"].isoformat()
        writer.writerow(_plain_cell(row[column]) for column in EXPORT_COLUMNS)


def _made_label(message: Message) -> str:
    """What a reply made, each thing once: "Visual: Park visits; Page: Trail map"."""
    things = {version.group_id: version for version in message.artifacts.all()}
    return "; ".join(
        f"{thing.get_kind_display()}: {thing.title}" for thing in things.values()
    )


def _model_label(message: Message) -> str:
    if message.llm_id:
        return message.llm.name
    return message.llm_name or message.litellm_model_name or ""


def _plain_cell(value):
    if isinstance(value, str) and value.startswith(_FORMULA_LEADS):
        return f"'{value}"
    return value
