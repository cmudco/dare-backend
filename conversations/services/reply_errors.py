"""Why the latest attempt to answer in a chat failed: the alert is gone once dismissed."""

from django.utils import timezone

from conversations.constants import ANSWER_ERROR_CODES
from conversations.models import Conversation
from conversations.services.reply_news import announce_failed_reply
from notifications.services import announce


def record_error(conversation_pk: int, code: str, message: str) -> None:
    _save(
        conversation_pk,
        {"code": code, "message": message, "at": timezone.now().isoformat()},
    )
    if code in ANSWER_ERROR_CODES:
        announce(announce_failed_reply, conversation_pk)


def clear_error(conversation_pk: int) -> None:
    _save(conversation_pk, None)


def _save(conversation_pk: int, last_error: dict | None) -> None:
    # A queryset update: concurrent tasks hold other copies of this row.
    Conversation._base_manager.filter(pk=conversation_pk).update(last_error=last_error)
