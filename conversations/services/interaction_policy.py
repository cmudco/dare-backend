"""Interaction modes, enforced where tools run.

- Manual: one action per reply, so nothing the AI finds decides what it does next.
  Calls made together are one action, and so is a web search or code run by the
  provider. Preparing is none: a look at saved tool results, reading a skill, or a
  service's setup tools. Every call to a connected service asks first. The
  provider's own tools cannot ask, so they are held back until the user allows
  them, whatever the chat's agent or project set.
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
from typing import Any, Dict, FrozenSet, Iterable, List, Optional, Tuple, Union

from channels.db import database_sync_to_async

from artifacts.constants import USE_SKILL
from conversations.constants import (
    OPEN_TOOL_CALLS,
    SEARCH_TOOL_RESULTS,
    TOOL_APPROVAL_POLL_SECONDS,
    TOOL_APPROVAL_TIMEOUT_SECONDS,
    ProviderTool,
    ToolCallOrigin,
    ToolCallStatus,
)
from conversations.models import Conversation, MessageToolCall
from conversations.services.reply_news import announce_approval_needed
from core.services.provider_tool_requests import REQUESTED_TOOLS
from core.services.tool_loop.events import ToolEventEmitter
from core.services.tool_loop.policy import (
    STOPPED_WHILE_RUNNING,
    ProposedCall,
    ToolLoopPolicy,
    ToolRefusal,
)
from mcp.models import MCPServer
from mcp.services.mcp_tool_executor import mcp_tool_executor
from notifications.services import announce
from users.constants import AuthSourceChoice, InteractionMode
from users.models import User

# The limits below would stop a second action anyway, but a model that plans for one
# ends with an answer the user can act on instead of a refused call.
MANUAL_OPENING_NOTE = (
    "# One action per reply\n"
    "The user guides this chat one action at a time. In this reply take only the "
    "first action the request needs: a web search, a page read, a code run, or a "
    "set of tool calls that do not depend on each other's results. When it covers "
    "several items, call the tool for all of them at once. Never let one "
    "action's result lead to another action in the same reply. Then answer from "
    "that result and say plainly what is not done yet. This overrides any "
    "instruction to work through several steps. Preparing is not an action: looking "
    "in saved results, finding which tool to use, reading how to call it, or asking "
    "the user to allow it. Never end the reply on preparation: go on to the action "
    "itself while tools are open to you. When the request needs something looked up or "
    "run, call for that now: do not answer from memory first and leave it as the next "
    "step. If it needs no tool, just answer."
)
MANUAL_SETUP_NOTE = (
    "These tools only prepare: {tools}. After one of them, go on in this same reply "
    "to the call that does the work, unless its result is what the user asked for."
)
MANUAL_TOOLS_OFF_NOTE = (
    "These are switched off for this chat: {tools}. If the request needs one, say so "
    "in one sentence, and that the user can switch it on in the chat settings (the "
    "gear icon). Otherwise do not mention them."
)
NEXT_STEP_IN_TEXT_NOTE = (
    "If more is needed, end by saying what the next step would be and let the user "
    "decide."
)
NEXT_STEP_BUTTON_NOTE = (
    "When part of the request is still to be done, end the reply with the next step "
    "in this tag, on its own last line: <dare-next-step>Get the top posts from "
    "r/books and r/history</dare-next-step>. Write it as an instruction to you of "
    "at most 15 words that names what it works on and makes sense on its own. Name "
    "the action, never the preparation for it. DARE "
    "hides the tag and shows the step on a button right under the reply. So the reply "
    "itself must not describe what comes next, offer it, or ask whether to go on. "
    "When the request is answered, leave the tag out: never offer extra work."
)
MANUAL_STEP_NOTE = (
    "[Automatic note, not from the user] The user guides this chat one step at a "
    "time, so no further tool calls will run in this reply. Answer from the "
    "results above and say plainly what is not done yet. A result that tells you to put "
    "something right has to wait too: say what failed and make the repair the next "
    "step, because the user has to ask for it."
)


# Neither a look at saved tool results, reading a skill nor a question to the user is an
# action, and nor are the setup tools of a connected service.
NO_ACTION_TOOLS = frozenset({SEARCH_TOOL_RESULTS, USE_SKILL, *REQUESTED_TOOLS})


@dataclass(frozen=True)
class InteractionRules:
    mode: str
    approved_tools: List[str]
    # The provider tools that are on in this mode.
    provider_tools: List[str]
    # Tools of connected services that only prepare for another call; Manual only.
    setup_tools: FrozenSet[str]


def _setup_tools() -> FrozenSet[str]:
    return frozenset(
        f"{slug}__{tool}"
        for slug, tools in MCPServer.active_objects.exclude(setup_tools=[]).values_list(
            "slug", "setup_tools"
        )
        for tool in tools
    )


def rules_for(conversation_pk: Any) -> InteractionRules:
    """The chat's own mode, else its owner's default."""
    override, default, approved_tools, manual_tools, *switches = (
        Conversation._base_manager.values_list(
            "interaction_mode",
            "user__interaction_mode",
            "approved_tools",
            "manual_tools",
            *(tool.turn_key for tool in ProviderTool),
        ).get(pk=conversation_pk)
    )
    mode = override or default
    return InteractionRules(
        mode=mode,
        approved_tools=approved_tools,
        provider_tools=(
            manual_tools
            if mode == InteractionMode.MANUAL
            else [tool for tool, on in zip(ProviderTool, switches) if on]
        ),
        setup_tools=(_setup_tools() if mode == InteractionMode.MANUAL else frozenset()),
    )


def hold_manual_tools(
    conversation: Conversation, message_data: Dict[str, Any]
) -> Tuple[str, ...]:
    """In Manual, switch off the provider tools the user has not turned on, and
    name the ones the model may ask for instead."""
    rules = rules_for(conversation.pk)
    if rules.mode != InteractionMode.MANUAL:
        return ()
    held = [tool for tool in ProviderTool if tool not in rules.provider_tools]
    # An assessment drops the switches of the tools its instructor left out.
    allowed = tuple(
        tool
        for tool in held
        if conversation.assessment_id is None or tool.turn_key in message_data
    )
    for tool in held:
        message_data[tool.turn_key] = False
    return allowed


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


class _ModePolicy(ToolLoopPolicy):
    """The rules every turn in a DARE chat shares, whoever answers it."""

    # How a Manual reply names the step the user may take next.
    next_step_note = NEXT_STEP_IN_TEXT_NOTE

    def __init__(self, conversation, user) -> None:
        self._conversation = conversation
        self._user = user

    async def _rules(self) -> InteractionRules:
        return await database_sync_to_async(rules_for)(self._conversation.pk)

    async def opening_note(self, tools: List[Dict[str, Any]]) -> Optional[str]:
        rules = await self._rules()
        if rules.mode != InteractionMode.MANUAL or not tools:
            return None
        notes = [MANUAL_OPENING_NOTE, self.next_step_note]
        names = {tool.get("function", {}).get("name") for tool in tools}
        if setup := sorted(names & rules.setup_tools):
            notes.insert(1, MANUAL_SETUP_NOTE.format(tools=", ".join(setup)))
        return "\n\n".join(notes)

    async def stop_note(
        self, called: List[str], hosted_tool_ran: bool
    ) -> Optional[str]:
        rules = await self._rules()
        if rules.mode != InteractionMode.MANUAL:
            return None
        if not _took_action(called, hosted_tool_ran, rules):
            return None
        return f"{MANUAL_STEP_NOTE}\n\n{self.next_step_note}"


def _took_action(
    called: Iterable[str], hosted_tool_ran: bool, rules: InteractionRules
) -> bool:
    no_action = NO_ACTION_TOOLS | rules.setup_tools
    return hosted_tool_ran or any(name not in no_action for name in called)


def _is_next_step(call: ProposedCall, rules: InteractionRules) -> bool:
    return (
        rules.mode == InteractionMode.MANUAL
        and _took_action(call.earlier_calls, call.after_hosted_tool, rules)
        and call.name != SEARCH_TOOL_RESULTS
    )


def _must_ask(call: ProposedCall, rules: InteractionRules) -> bool:
    if _is_next_step(call, rules):
        return False
    if call.asks_for:
        return call.asks_for not in rules.provider_tools
    return (
        call.origin == ToolCallOrigin.MCP
        and rules.mode != InteractionMode.AUTOMATED
        and call.name not in rules.approved_tools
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
        self._emitter: Optional[ToolEventEmitter] = None
        self._asked: Dict[str, MessageToolCall] = {}
        self._answer_by = 0.0

    async def limit_note(self) -> Optional[str]:
        return self.next_step_note

    async def ask(self, calls: List[ProposedCall], emitter: ToolEventEmitter) -> None:
        self._emitter = emitter
        rules = await self._rules()
        self._asked = await self._open([c for c in calls if _must_ask(c, rules)])

    async def _open(self, calls: List[ProposedCall]) -> Dict[str, MessageToolCall]:
        """Put these calls on the user's card."""
        self._answer_by = (
            asyncio.get_running_loop().time() + TOOL_APPROVAL_TIMEOUT_SECONDS
        )
        rows = {call.id: await self._open_request(call) for call in calls}
        if calls:
            await database_sync_to_async(announce)(
                announce_approval_needed, self._conversation, self._message.id, calls
            )
        for call in calls:
            await self._emitter.tool_call_awaiting_approval(
                call.id,
                call.name,
                call.server_slug,
                call.origin,
                call.round_index,
                call.arguments,
            )
        return rows

    async def review(self, call: ProposedCall) -> Union[ProposedCall, ToolRefusal]:
        if call.id not in self._asked:
            rules = await self._rules()
            if _is_next_step(call, rules):
                return ToolRefusal.NEXT_STEP
            if not _must_ask(call, rules):
                return call
            # The user moved to a mode that asks after this round had started.
            self._asked.update(await self._open([call]))
        row = self._asked[call.id]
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

    async def opening_note(self, tools: List[Dict[str, Any]]) -> Optional[str]:
        rules = await self._rules()
        off = [t.label for t in ProviderTool if t not in rules.provider_tools]
        # An assessment's instructor decides which tools exist at all.
        if (
            rules.mode != InteractionMode.MANUAL
            or not off
            or self._conversation.assessment_id
        ):
            return await super().opening_note(tools)
        notes = [await super().opening_note(tools)]
        notes.append(MANUAL_TOOLS_OFF_NOTE.format(tools=", ".join(off)))
        return "\n\n".join(note for note in notes if note)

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
            status__in=OPEN_TOOL_CALLS,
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
