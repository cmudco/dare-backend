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
from dataclasses import dataclass, replace
from typing import Any, Dict, Iterable, List, Optional, Union

from channels.db import database_sync_to_async

from conversations.constants import (
    MAX_NEXT_STEP_CHARS,
    SEARCH_TOOL_RESULTS,
    TOOL_APPROVAL_POLL_SECONDS,
    TOOL_APPROVAL_TIMEOUT_SECONDS,
    NextActionKind,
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
from core.services.tool_loop.reply_tags import NEXT_STEP_TAG, TURN_ON_TAG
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
    "that result and say plainly what is not done yet. This overrides any "
    "instruction to work through several steps. If the request needs no tool, just "
    "answer."
)
MANUAL_TOOLS_OFF_NOTE = (
    "# Tools that are off\n"
    "This chat is in Manual mode, and the user has not turned on: {tools}. If the "
    "request needs one of these, say in one sentence which one is off and that the "
    "mode menu next to the model name turns it on, then help as far as you can "
    "without it. Never present what you remember as if you had just looked it up. "
    "Say nothing about these tools when the request does not need them. When you "
    f"name one as needed, end the reply with <{TURN_ON_TAG}>its id</{TURN_ON_TAG}>, "
    "and no other tag; the ids are {ids}. DARE hides the tag and shows a button that "
    "turns the tool on and asks again."
)
NEXT_STEP_IN_TEXT_NOTE = (
    "If more is needed, end by saying what the next step would be and let the user "
    "decide."
)
NEXT_STEP_BUTTON_NOTE = (
    "When part of the request is still to be done, end the reply with the next step "
    f"in this tag, on its own last line: <{NEXT_STEP_TAG}>Get the top posts from "
    f"r/books and r/history</{NEXT_STEP_TAG}>. Write it as an instruction to you of "
    "at most 15 words that names what it works on and makes sense on its own. DARE "
    "hides the tag and shows the step on a button right under the reply. So the reply "
    "itself must not describe what comes next, offer it, or ask whether to go on. "
    "When the request is answered, leave the tag out: never offer extra work."
)
MANUAL_STEP_NOTE = (
    "[Automatic note, not from the user] The user guides this chat one step at a "
    "time, so no further tool calls will run in this reply. Answer from the "
    "results above and say plainly what is not done yet."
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


def next_action(
    conversation_pk: Any, reply_tags: Dict[str, str], rounds_capped: bool
) -> Optional[Dict[str, str]]:
    """The button a finished reply gets, from what the model tagged."""
    rules = rules_for(conversation_pk)
    tool = reply_tags.get(TURN_ON_TAG)
    if (
        rules.mode == InteractionMode.MANUAL
        and tool in ProviderTool.values
        and tool not in rules.manual_tools
    ):
        return {"kind": NextActionKind.TURN_ON, "tool": tool}
    if step := reply_tags.get(NEXT_STEP_TAG):
        kind = NextActionKind.CARRY_ON if rounds_capped else NextActionKind.NEXT_STEP
        return {"kind": kind, "step": step[:MAX_NEXT_STEP_CHARS]}
    return None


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

    # How a Manual reply names the step the user may take next.
    next_step_note = NEXT_STEP_IN_TEXT_NOTE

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
        return [MANUAL_OPENING_NOTE, self.next_step_note] if has_tools else []

    async def stop_note(self) -> Optional[str]:
        rules = await self._rules()
        if rules.mode != InteractionMode.MANUAL:
            return None
        return f"{MANUAL_STEP_NOTE}\n\n{self.next_step_note}"

    async def limit_note(self) -> Optional[str]:
        return None

    async def ask(self, calls: List[ProposedCall], emitter: ToolEventEmitter) -> None:
        return None


def _is_next_step(call: ProposedCall, rules: InteractionRules) -> bool:
    return (
        rules.mode == InteractionMode.MANUAL
        and call.after_hosted_tool
        and call.name != SEARCH_TOOL_RESULTS
    )


def _must_ask(call: ProposedCall, rules: InteractionRules) -> bool:
    return (
        call.origin == ToolCallOrigin.MCP
        and rules.mode != InteractionMode.AUTOMATED
        and call.name not in rules.approved_tools
        and not _is_next_step(call, rules)
    )


class ChatToolPolicy(_ModePolicy):
    """One model answering a chat: the turn waits on the card shown to the user.

    A waiting call is a ``MessageToolCall`` row, so the card survives a reload and
    the answer can arrive through any worker. An approved one is ``PENDING`` until
    its turn to run comes, so a Stop in between can say that it never ran.
    """

    next_step_note = NEXT_STEP_BUTTON_NOTE

    def __init__(self, message, conversation, user) -> None:
        super().__init__(conversation, user)
        self._message = message
        self._asked: Dict[str, MessageToolCall] = {}
        self._answer_by = 0.0

    def _manual_notes(self, rules: InteractionRules, has_tools: bool) -> List[str]:
        notes = super()._manual_notes(rules, has_tools)
        off = [tool for tool in ProviderTool if tool not in rules.manual_tools]
        # In an assessment the instructor decides which of them exist at all.
        if off and self._conversation.assessment_id is None:
            notes.append(
                MANUAL_TOOLS_OFF_NOTE.format(
                    tools=", ".join(tool.label for tool in off),
                    ids=", ".join(off),
                )
            )
        return notes

    async def limit_note(self) -> Optional[str]:
        return self.next_step_note

    async def ask(self, calls: List[ProposedCall], emitter: ToolEventEmitter) -> None:
        rules = await self._rules()
        waiting = [call for call in calls if _must_ask(call, rules)]
        self._answer_by = (
            asyncio.get_running_loop().time() + TOOL_APPROVAL_TIMEOUT_SECONDS
        )
        self._asked = {call.id: await self._open_request(call) for call in waiting}
        for call in waiting:
            await emitter.tool_call_awaiting_approval(
                call.id,
                call.name,
                call.server_slug,
                call.origin,
                call.round_index,
                call.arguments,
            )

    async def review(self, call: ProposedCall) -> Union[ProposedCall, ToolRefusal]:
        row = self._asked.get(call.id)
        if row is None:
            if _is_next_step(call, await self._rules()):
                return ToolRefusal.NEXT_STEP
            return call
        while asyncio.get_running_loop().time() < self._answer_by:
            await asyncio.sleep(TOOL_APPROVAL_POLL_SECONDS)
            await row.arefresh_from_db(fields=["status", "arguments"])
            if row.status != ToolCallStatus.AWAITING_CONFIRMATION:
                return await self._answered(call, row)
        # An answer that lands together with the deadline still wins.
        if await self._close(row, ToolRefusal.EXPIRED):
            return ToolRefusal.EXPIRED
        await row.arefresh_from_db(fields=["status", "arguments"])
        return await self._answered(call, row)

    async def _answered(
        self, call: ProposedCall, row: MessageToolCall
    ) -> Union[ProposedCall, ToolRefusal]:
        if row.status == ToolCallStatus.CANCELLED:
            return ToolRefusal.SKIPPED
        row.status = ToolCallStatus.EXECUTING
        await row.asave(update_fields=["status", "updated_at"])
        if row.arguments == call.arguments:
            return call
        return replace(call, arguments=row.arguments, edited=True)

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
    def _close(self, row: MessageToolCall, refusal: ToolRefusal) -> bool:
        return bool(close_requests({"pk": row.pk}, refusal))


class EnsembleToolPolicy(_ModePolicy):
    """A panel or council: several models run at once, so none may stop to ask,
    and a change let through would happen once per model."""

    async def review(self, call: ProposedCall) -> Union[ProposedCall, ToolRefusal]:
        if _is_next_step(call, await self._rules()):
            return ToolRefusal.NEXT_STEP
        if call.origin != ToolCallOrigin.MCP or await mcp_tool_executor.is_read_only(
            self._user, call.server_slug, call.bare_name
        ):
            return call
        return ToolRefusal.NEEDS_SINGLE_MODEL


def settle_open_calls(message_ids: Iterable[int]) -> List[MessageToolCall]:
    """Close, and return, the calls still open on replies whose turns are over."""
    calls = list(
        MessageToolCall.objects.filter(
            message_id__in=message_ids,
            status__in=(
                ToolCallStatus.AWAITING_CONFIRMATION,
                ToolCallStatus.PENDING,
                ToolCallStatus.EXECUTING,
            ),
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
