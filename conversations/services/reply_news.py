"""Tells a user how the answers in their chats are getting on."""

from typing import Iterable, List

from django.utils.translation import gettext as _

from artifacts.services.artifact_service import standing_versions
from conversations.constants import (
    DEFAULT_CONVERSATION_TITLE,
    TOOL_APPROVAL_TIMEOUT_SECONDS,
    ConversationSource,
    ProviderTool,
)
from conversations.models import Conversation, Message
from conversations.socket_server import is_watched
from core.services.tool_loop.policy import ProposedCall
from mcp.models import MCPServer
from notifications.constants import NotificationCategory
from notifications.services import notify, notify_problem, occurrence, settle


def _own_chat(conversation_pk: int) -> Conversation | None:
    return Conversation.active_objects.filter(
        pk=conversation_pk, source=ConversationSource.DARE, user__isnull=False
    ).first()


def _has_title(chat: Conversation) -> bool:
    return bool(chat.title) and chat.title != DEFAULT_CONVERSATION_TITLE


def _name(conversation_pk: int) -> str:
    return f"chat:{conversation_pk}"


def chat_moves_on(user_id: int, *conversation_pks: int) -> None:
    """The user goes on in them or deleted them, so what they last asked or said is
    over."""
    settle(user_id, *map(_name, conversation_pks))


def _place(chat: Conversation) -> dict:
    return {
        "path": f"/conversation/{chat.conversation_id}",
        "project_id": chat.project_id,
    }


def announce_failed_reply(conversation_pk: int) -> None:
    chat = _own_chat(conversation_pk)
    if chat is None:
        return
    notify_problem(
        chat.user_id,
        (
            _("Your reply in “{title}” didn't finish").format(title=chat.title)
            if _has_title(chat)
            else _("Your reply didn't finish")
        ),
        key=occurrence(_name(chat.pk)),
        **_place(chat),
    )


def _announce_next_step(chat: Conversation, step: str) -> None:
    notify(
        chat.user_id,
        title=(
            _("“{title}” waits for your next step").format(title=chat.title)
            if _has_title(chat)
            else _("Your chat waits for your next step")
        ),
        message=step,
        category=NotificationCategory.INFO,
        action_label=_("Review it"),
        key=occurrence(_name(chat.pk)),
        **_place(chat),
    )


def announce_finished_reply(message: Message) -> None:
    """Good news only to a user who is not looking at the chat; a reply that waits
    for a next step is told in any case, because they may leave without taking it."""
    chat = _own_chat(message.conversation_id)
    if chat is None:
        return
    # Ask DARE is away during an assessment, and its chats close with it.
    if message.next_action and chat.assessment_id is None:
        return _announce_next_step(chat, message.next_action["step"])
    if is_watched(chat.conversation_id):
        return
    made = standing_versions().filter(message=message).order_by("id").first()
    if made is not None:
        title = _("{kind} “{title}” is ready").format(
            kind=made.get_kind_display(), title=made.title
        )
    elif message.deliberation is not None:
        title = _("Your {ensemble} has an answer").format(
            ensemble=message.deliberation["depth"]
        )
    else:
        title = _("Your reply is ready")
    notify(
        chat.user_id,
        title=title,
        message=(
            _("In “{title}”.").format(title=chat.title)
            if _has_title(chat)
            else _("Read it in the chat.")
        ),
        category=NotificationCategory.SUCCESS,
        **_place(chat),
    )


def _approval(message_id: int) -> str:
    return f"approval:{message_id}"


def _tools(calls: List[ProposedCall]) -> str:
    """The services and provider tools the calls would use, as the user knows them."""
    servers = dict(
        MCPServer.active_objects.filter(
            slug__in=[call.server_slug for call in calls if call.server_slug]
        ).values_list("slug", "name")
    )
    names = [
        (
            str(ProviderTool(call.asks_for).label)
            if call.asks_for
            else servers.get(call.server_slug, call.name)
        )
        for call in calls
    ]
    return ", ".join(dict.fromkeys(names))


def announce_approval_needed(
    chat: Conversation, message_id: int, calls: List[ProposedCall]
) -> None:
    """Also while the chat is open: the user may leave it without an answer."""
    notify(
        chat.user_id,
        title=_("OK to use {tools}?").format(tools=_tools(calls)),
        message=_(
            "{chat} waits {minutes} minutes for your answer, then goes on without it."
        ).format(
            chat=(
                _("“{title}”").format(title=chat.title)
                if _has_title(chat)
                else _("Your chat")
            ),
            minutes=TOOL_APPROVAL_TIMEOUT_SECONDS // 60,
        ),
        category=NotificationCategory.INFO,
        action_label=_("Review it"),
        key=occurrence(_approval(message_id)),
        **_place(chat),
    )


def approval_settled(user_id: int, message_ids: Iterable[int]) -> None:
    settle(user_id, *map(_approval, message_ids))
