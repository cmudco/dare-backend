"""Tells a user that an answer they were waiting for did not come through."""

from django.utils.translation import gettext as _

from conversations.constants import DEFAULT_CONVERSATION_TITLE, ConversationSource
from conversations.models import Conversation
from notifications.services import notify_problem


def announce_failed_reply(conversation_pk: int) -> None:
    chat = Conversation.active_objects.filter(
        pk=conversation_pk, source=ConversationSource.DARE, user__isnull=False
    ).first()
    if chat is None:
        return
    notify_problem(
        chat.user_id,
        (
            _("Your reply in “{title}” didn't finish").format(title=chat.title)
            if chat.title and chat.title != DEFAULT_CONVERSATION_TITLE
            else _("Your reply didn't finish")
        ),
        path=f"/conversation/{chat.conversation_id}",
    )
