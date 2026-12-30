"""The user's answer to the tool calls that are waiting for approval."""

from typing import Any, Dict, List

from asgiref.sync import async_to_sync
from django.db import transaction

from conversations.constants import ToolApprovalDecision, ToolCallStatus
from conversations.models import Conversation, MessageToolCall
from conversations.services import generation_registry
from conversations.services.interaction_policy import close_requests
from conversations.services.reply_news import approval_settled
from core.services.provider_tool_requests import REQUESTED_TOOLS
from core.services.tool_loop.policy import ToolRefusal
from notifications.services import announce


class ToolApprovalClosed(Exception):
    """A call is no longer waiting: answered elsewhere, expired, or its turn ended."""


def answer_tool_approvals(
    conversation: Conversation, message_id: int, answers: Dict[str, Dict[str, Any]]
) -> List[MessageToolCall]:
    """Record the answer to each named call, or to none if one is no longer waiting.

    ``answers`` maps a call's id to its ``decision`` and, when the user changed
    them, its ``arguments``. The waiting turn picks the answers up from the rows,
    which are returned as they now stand.
    """
    turn_is_live = async_to_sync(generation_registry.live_ids)(
        conversation.id, [message_id]
    )
    if not turn_is_live:
        close_requests(
            {"message_id": message_id, "message__conversation": conversation},
            ToolRefusal.EXPIRED,
        )
        raise ToolApprovalClosed()
    with transaction.atomic():
        calls = list(
            MessageToolCall.objects.select_for_update(of=("self",)).filter(
                message__conversation=conversation,
                message_id=message_id,
                tool_call_id__in=answers,
                status=ToolCallStatus.AWAITING_CONFIRMATION,
            )
        )
        if len(calls) != len(answers):
            raise ToolApprovalClosed()
        always = []
        for call in calls:
            answer = answers[call.tool_call_id]
            if answer["decision"] == ToolApprovalDecision.SKIP:
                call.status = ToolCallStatus.CANCELLED
                call.error = str(ToolRefusal.SKIPPED.label)
            else:
                call.status = ToolCallStatus.PENDING
                call.arguments = answer.get("arguments", call.arguments)
            call.save(update_fields=["status", "error", "arguments", "updated_at"])
            if answer["decision"] == ToolApprovalDecision.APPROVE_IN_CHAT:
                always.append(call.tool_name)
        if always:
            _approve_in_chat(conversation, always)
        others_wait = MessageToolCall.objects.filter(
            message_id=message_id, status=ToolCallStatus.AWAITING_CONFIRMATION
        ).exists()
        if not others_wait:
            announce(approval_settled, conversation.user_id, [message_id])
    return calls


def _approve_in_chat(conversation: Conversation, tool_names: List[str]) -> None:
    """A provider tool is turned on for the chat; any other tool stops asking."""
    conversation.refresh_from_db(
        fields=["approved_tools", "manual_tools"],
        from_queryset=Conversation.active_objects.select_for_update(),
    )
    approved = [name for name in tool_names if name not in REQUESTED_TOOLS]
    turned_on = [REQUESTED_TOOLS[n] for n in tool_names if n in REQUESTED_TOOLS]
    conversation.approved_tools = list(
        dict.fromkeys([*conversation.approved_tools, *approved])
    )
    conversation.manual_tools = list(
        dict.fromkeys([*conversation.manual_tools, *turned_on])
    )
    conversation.save(update_fields=["approved_tools", "manual_tools", "updated_at"])
