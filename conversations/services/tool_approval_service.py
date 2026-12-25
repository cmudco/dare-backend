"""The user's answer to a tool call that is waiting for approval."""

from asgiref.sync import async_to_sync
from django.db import transaction

from conversations.constants import ToolApprovalDecision, ToolCallStatus
from conversations.models import Conversation, MessageToolCall
from conversations.services import generation_registry
from conversations.services.interaction_policy import close_requests
from core.services.tool_loop.policy import ToolRefusal


class ToolApprovalClosed(Exception):
    """The call is no longer waiting: answered elsewhere, expired, or its turn ended."""


def answer_tool_approval(
    conversation: Conversation, message_id: int, tool_call_id: str, decision: str
) -> None:
    """Record the decision; the turn waiting on it picks it up from the row."""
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
        call = (
            MessageToolCall.objects.select_for_update(of=("self",))
            .filter(
                message__conversation=conversation,
                message_id=message_id,
                tool_call_id=tool_call_id,
                status=ToolCallStatus.AWAITING_CONFIRMATION,
            )
            .first()
        )
        if call is None:
            raise ToolApprovalClosed()
        if decision == ToolApprovalDecision.SKIP:
            call.status = ToolCallStatus.CANCELLED
            call.error = str(ToolRefusal.SKIPPED.label)
        else:
            call.status = ToolCallStatus.EXECUTING
        call.save(update_fields=["status", "error", "updated_at"])
        if decision == ToolApprovalDecision.APPROVE_IN_CHAT:
            _approve_in_chat(conversation, call.tool_name)


def _approve_in_chat(conversation: Conversation, tool_name: str) -> None:
    locked = Conversation.active_objects.select_for_update().get(pk=conversation.pk)
    if tool_name not in locked.approved_tools:
        locked.approved_tools = [*locked.approved_tools, tool_name]
        locked.save(update_fields=["approved_tools", "updated_at"])
