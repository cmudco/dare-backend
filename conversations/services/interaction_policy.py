"""Interaction modes, enforced where tools run.

- Manual: one tool step per reply; calls that change something ask first.
- Augmented: as many steps as the loop allows; the same calls ask first.
- Automated: nothing asks. It grants no tool, data or spending permission.

A panel or council never changes anything in a connected service, whatever the
mode: every model runs its own tools, so one request would be carried out once
per model.

The mode is read from the database at each decision, so switching it while an
answer is running takes effect on the next step.
"""

import asyncio
from dataclasses import dataclass
from typing import Any, Dict, Iterable, List, Optional

from channels.db import database_sync_to_async

from conversations.constants import (
    TOOL_APPROVAL_POLL_SECONDS,
    TOOL_APPROVAL_TIMEOUT_SECONDS,
    ToolCallOrigin,
    ToolCallStatus,
)
from conversations.models import Conversation, MessageToolCall
from core.services.tool_loop.events import ToolEventEmitter
from core.services.tool_loop.policy import (
    STOPPED_WHILE_RUNNING,
    ProposedCall,
    ToolRefusal,
)
from mcp.services.mcp_tool_executor import mcp_tool_executor
from users.constants import AuthSourceChoice, InteractionMode
from users.models import User

MANUAL_STEP_NOTE = (
    "[Automatic note, not from the user] The user guides this chat one step at a "
    "time, so no further tool calls will run in this reply. Answer from the "
    "results above. If more is needed, say what the next step would be and let "
    "the user decide."
)


@dataclass(frozen=True)
class InteractionRules:
    mode: str
    approved_tools: List[str]


def rules_for(conversation_pk: Any) -> InteractionRules:
    """The chat's own mode, else its owner's default."""
    override, approved_tools, default = Conversation._base_manager.values_list(
        "interaction_mode", "approved_tools", "user__interaction_mode"
    ).get(pk=conversation_pk)
    return InteractionRules(mode=override or default, approved_tools=approved_tools)


def assistant_mode(user, conversation_id: Optional[str]) -> str:
    """Ask DARE follows the user's open chat when that chat has its own mode."""
    override = (
        Conversation.active_objects.filter(user=user, conversation_id=conversation_id)
        .values_list("interaction_mode", flat=True)
        .first()
        if conversation_id
        else None
    )
    return override or User.objects.values_list("interaction_mode", flat=True).get(
        pk=user.pk
    )


def can_ask(user, platform: Optional[str]) -> bool:
    """Socratic Bots and public chats have no approval card to answer, so a turn
    waiting for one would hang; their tools were set by the bot's owner."""
    return user is not None and platform == AuthSourceChoice.DARE


class _ModePolicy:
    """The rules every turn in a DARE chat shares, whoever answers it."""

    def __init__(self, conversation, user) -> None:
        self._conversation = conversation
        self._user = user

    async def _rules(self) -> InteractionRules:
        return await database_sync_to_async(rules_for)(self._conversation.pk)

    async def stop_note(self) -> Optional[str]:
        rules = await self._rules()
        return MANUAL_STEP_NOTE if rules.mode == InteractionMode.MANUAL else None

    async def _may_change_something(self, call: ProposedCall) -> bool:
        # DARE's own tools read the user's sources or add an artifact to this
        # chat; only a connected service can change something outside it.
        if call.origin != ToolCallOrigin.MCP:
            return False
        return not await mcp_tool_executor.runs_without_approval(
            self._user, call.server_slug, call.bare_name
        )


class ChatToolPolicy(_ModePolicy):
    """One model answering a chat: the turn waits on the card shown to the user.

    The waiting call is a ``MessageToolCall`` row, so the card survives a reload
    and the answer can arrive through any worker.
    """

    def __init__(self, message, conversation, user) -> None:
        super().__init__(conversation, user)
        self._message = message

    async def review(
        self, call: ProposedCall, emitter: ToolEventEmitter
    ) -> Optional[ToolRefusal]:
        rules = await self._rules()
        if (
            rules.mode == InteractionMode.AUTOMATED
            or call.name in rules.approved_tools
            or not await self._may_change_something(call)
        ):
            return None
        row = await self._open_request(call)
        await emitter.tool_call_awaiting_approval(
            call.id,
            call.name,
            call.server_slug,
            call.origin,
            call.round_index,
            call.arguments,
        )
        return await self._answer(row)

    async def _answer(self, row: MessageToolCall) -> Optional[ToolRefusal]:
        deadline = asyncio.get_running_loop().time() + TOOL_APPROVAL_TIMEOUT_SECONDS
        while asyncio.get_running_loop().time() < deadline:
            await asyncio.sleep(TOOL_APPROVAL_POLL_SECONDS)
            status = await self._status(row)
            if status != ToolCallStatus.AWAITING_CONFIRMATION:
                return _refusal(status)
        # An answer that lands together with the deadline still wins.
        if await self._close(row, ToolRefusal.EXPIRED):
            return ToolRefusal.EXPIRED
        return _refusal(await self._status(row))

    @database_sync_to_async
    def _open_request(self, call: ProposedCall) -> MessageToolCall:
        return MessageToolCall.objects.create(
            message=self._message,
            tool_call_id=call.id,
            server_slug=call.server_slug,
            origin=call.origin,
            tool_name=call.name,
            arguments=call.arguments,
            round_index=call.round_index,
            status=ToolCallStatus.AWAITING_CONFIRMATION,
            requires_confirmation=True,
        )

    @database_sync_to_async
    def _status(self, row: MessageToolCall) -> str:
        return MessageToolCall.objects.values_list("status", flat=True).get(pk=row.pk)

    @database_sync_to_async
    def _close(self, row: MessageToolCall, refusal: ToolRefusal) -> bool:
        return bool(close_requests({"pk": row.pk}, refusal))


class EnsembleToolPolicy(_ModePolicy):
    """A panel or council: several models run at once, so none may stop to ask,
    and a change let through would happen once per model."""

    async def review(
        self, call: ProposedCall, emitter: ToolEventEmitter
    ) -> Optional[ToolRefusal]:
        if await self._may_change_something(call):
            return ToolRefusal.NEEDS_SINGLE_MODEL
        return None


def _refusal(status: str) -> Optional[ToolRefusal]:
    return ToolRefusal.SKIPPED if status == ToolCallStatus.CANCELLED else None


def settle_open_calls(message_ids: Iterable[int]) -> List[MessageToolCall]:
    """Close, and return, the calls still open on replies whose turns are over."""
    calls = list(
        MessageToolCall.objects.filter(
            message_id__in=message_ids,
            status__in=(ToolCallStatus.AWAITING_CONFIRMATION, ToolCallStatus.EXECUTING),
        )
    )
    for call in calls:
        if call.status == ToolCallStatus.EXECUTING:
            call.status = ToolCallStatus.FAILED
            call.error = str(STOPPED_WHILE_RUNNING)
        else:
            call.status = ToolCallStatus.CANCELLED
            call.error = str(ToolRefusal.STOPPED.label)
    MessageToolCall.objects.bulk_update(calls, ["status", "error"])
    return calls


def close_requests(lookup: Dict[str, Any], refusal: ToolRefusal) -> int:
    """Refuse the matching calls that are still waiting; returns how many were."""
    return MessageToolCall.objects.filter(
        status=ToolCallStatus.AWAITING_CONFIRMATION, **lookup
    ).update(status=ToolCallStatus.CANCELLED, error=str(refusal.label))
