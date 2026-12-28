"""Closes the replies whose web process is gone.

A turn runs inside the web server and saves its reply when it ends, so a restart
leaves an empty one behind. A chat that is open closes its own as soon as its
socket is back; the sweep finds the others.
"""

import logging
import time
from datetime import timedelta
from typing import Iterable, List

from django.utils import timezone

from conversations.constants import ErrorCode, ErrorMessage
from conversations.models import UNANSWERED, Message
from conversations.services import generation_registry
from conversations.services.interaction_policy import settle_open_calls
from conversations.services.reply_errors import record_error
from conversations.services.reply_news import approval_settled
from notifications.services import announce

logger = logging.getLogger(__name__)

INTERRUPTED_REPLY = (
    "*This answer was interrupted before it finished. "
    "Your request is saved, so you can regenerate it.*"
)
# What was lost longer ago is no news; its chat still says so once it is opened.
STILL_NEWS = timedelta(days=1)


def close_interrupted_replies() -> int:
    """Close what a restart cut off in chats nobody has open; returns how many."""
    lost = _without_turn(
        Message.active_objects.filter(
            UNANSWERED, created_at__gte=timezone.now() - STILL_NEWS
        ).select_related("conversation")
    )
    if not lost:
        return 0
    # A busy server misses a few beats, a dead one misses them all.
    time.sleep(generation_registry.LIVE_TTL_SECONDS)
    lost = _without_turn(lost)
    settle_open_calls([reply.pk for reply in lost])
    for reply in lost:
        if reply.conversation.user_id is not None:
            announce(approval_settled, reply.conversation.user_id, [reply.pk])
    return len(close_lost_replies([reply.pk for reply in lost]))


def close_lost_replies(message_ids: List[int]) -> List[Message]:
    """Say in those of them that hold no answer that it was lost, and tell the user;
    returns these. None of them may have a running turn."""
    closed = []
    for reply in Message.active_objects.filter(UNANSWERED, pk__in=message_ids):
        if not Message._base_manager.filter(pk=reply.pk, message="").update(
            message=INTERRUPTED_REPLY
        ):
            continue
        reply.message = INTERRUPTED_REPLY
        record_error(
            reply.conversation_id, ErrorCode.STREAM_ERROR, ErrorMessage.INTERRUPTED
        )
        logger.warning("[journey] mid=%s marked interrupted", reply.pk)
        closed.append(reply)
    return closed


def _without_turn(replies: Iterable[Message]) -> List[Message]:
    found = list(replies)
    live = generation_registry.running(reply.pk for reply in found)
    return [reply for reply in found if reply.pk not in live]
