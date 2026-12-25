"""Interaction modes, enforced where tools run.

- Manual: one action per reply, so nothing the AI finds decides what it does next.
  Calls made together are one action; a web search or code run by the provider is
  one too, and a look at saved tool results is none. Every call to a connected
  service asks first. The provider's own tools cannot ask, so they stay off until
  the user turns them on for the chat, whatever its agent or project set.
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
    SEARCH_TOOL_RESULTS,
    TOOL_APPROVAL_POLL_SECONDS,
    TOOL_APPROVAL_TIMEOUT_SECONDS,
    ProviderTool,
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

# The limits below would stop a second action anyway, but a model that plans for one
# ends with an answer the user can act on instead of a refused call.
MANUAL_OPENING_NOTE = (
    "# One action per reply\n"
    "The user guides this chat one action at a time. In this reply take only the "
    "first action the request needs: a web search, a page read, a code run, or a "
    "set of tool calls that do not depend on each other's results. Never let one "
    "action's result lead to another action in the same reply. Then answer from "
    "that result, say plainly what is not done yet, and name the next step so the "
    "user can ask for it. This overrides any instruction to work through several "
    "steps. If the request needs no tool, just answer."
)
MANUAL_TOOLS_OFF_NOTE = (
    "# Tools that are off\n"
    "This chat is in Manual mode, and the user has not turned on: {tools}. If the "
    "request needs one of these, say in one sentence which one is off and that the "
    "mode menu next to the model name turns it on, then help as far as you can "
    "without it. Never present what you remember as if you had just looked it up. "
    "Say nothing about these tools when the request does not need them."
)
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
    manual_tools: List[str]


def rules_for(conversation_pk: Any) -> InteractionRules:
    """The chat's own mode, else its owner's default."""
    override, default, approved_tools, manual_tools = (
        Conversation._base_manager.values_list(
            "interaction_mode",
            "user__interaction_mode",
            "approved_tools",
            "manual_tools",
        ).get(pk=conversation_pk)
    )
    return InteractionRules(
        mode=override or default,
        approved_tools=approved_tools,
        manual_tools=manual_tools,
    )


def turn_off_manual_tools(conversation_pk: Any, message_data: Dict[str, Any]) -> None:
    """In Manual, switch off the provider tools the user has not turned on."""
    rules = rules_for(conversation_pk)
    if rules.mode != InteractionMode.MANUAL:
        return
    for tool in ProviderTool:
        if tool not in rules.manual_tools:
            message_data[tool.turn_key] = False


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

    async def opening_note(self, has_tools: bool) -> Optional[str]:
        rules = await self._rules()
        if rules.mode != InteractionMode.MANUAL:
            return None
        return "\n\n".join(self._manual_notes(rules, has_tools)) or None

    def _manual_notes(self, rules: InteractionRules, has_tools: bool) -> List[str]:
        return [MANUAL_OPENING_NOTE] if has_tools else []

    async def stop_note(self) -> Optional[str]:
        rules = await self._rules()
        return MANUAL_STEP_NOTE if rules.mode == InteractionMode.MANUAL else None


def _is_next_step(call: ProposedCall, rules: InteractionRules) -> bool:
    return (
        rules.mode == InteractionMode.MANUAL
        and call.after_hosted_tool
        and call.name != SEARCH_TOOL_RESULTS
    )


class ChatToolPolicy(_ModePolicy):
    """One model answering a chat: the turn waits on the card shown to the user.

    The waiting call is a ``MessageToolCall`` row, so the card survives a reload
    and the answer can arrive through any worker.
    """

    def __init__(self, message, conversation, user) -> None:
        super().__init__(conversation, user)
        self._message = message

    def _manual_notes(self, rules: InteractionRules, has_tools: bool) -> List[str]:
        notes = super()._manual_notes(rules, has_tools)
        off = [tool.label for tool in ProviderTool if tool not in rules.manual_tools]
        # In an assessment the instructor decides which of them exist at all.
        if off and self._conversation.assessment_id is None:
            notes.append(MANUAL_TOOLS_OFF_NOTE.format(tools=", ".join(off)))
        return notes

    async def review(
        self, call: ProposedCall, emitter: ToolEventEmitter
    ) -> Optional[ToolRefusal]:
        rules = await self._rules()
        if _is_next_step(call, rules):
            return ToolRefusal.NEXT_STEP
        if (
            rules.mode == InteractionMode.AUTOMATED
            or call.name in rules.approved_tools
            or call.origin != ToolCallOrigin.MCP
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
        if _is_next_step(call, await self._rules()):
            return ToolRefusal.NEXT_STEP
        if call.origin != ToolCallOrigin.MCP or await mcp_tool_executor.is_read_only(
            self._user, call.server_slug, call.bare_name
        ):
            return None
        return ToolRefusal.NEEDS_SINGLE_MODEL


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
