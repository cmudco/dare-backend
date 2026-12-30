"""Who decides whether a tool call the model made may run.

The loop asks its host's policy before every call and after every round, so a
limit holds whatever the prompt said or the model chose to do.
"""

from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Protocol, Tuple, Union

from django.db import models
from django.utils.translation import gettext_lazy as _

from core.services.tool_loop.events import ToolEventEmitter


class ToolRefusal(models.TextChoices):
    """Why a call was not run; the label is what the user reads."""

    SKIPPED = "skipped", _("You skipped this step.")
    EXPIRED = "expired", _("Nobody approved this step in time.")
    STOPPED = "stopped", _("The answer was stopped before this step ran.")
    NEXT_STEP = "next_step", _(
        "Manual mode does one action per reply. Ask for this next."
    )
    NOT_OFFERED = "not_offered", _("This chat has no such tool.")
    CUT_OFF = "cut_off", _("This step was cut off before its end, so it did not run.")
    UNREADABLE = "unreadable", _("This step could not be read, so it did not run.")
    NEEDS_SINGLE_MODEL = "needs_single_model", _(
        "Only a single model can do this; a panel or council would do it once "
        "per model."
    )


# A call that had been let through when its turn ended.
STOPPED_WHILE_RUNNING = _(
    "Stopped while this was running; it may still have taken effect."
)

# What the model reads in place of the tool's result.
REFUSAL_NOTES = {
    ToolRefusal.SKIPPED: (
        "Not run: DARE showed the user this call before sending it, and they "
        "pressed Skip. That is their own choice, made on the card rather than in "
        "a message. Do not call it again in this turn. Carry on without it, saying so "
        "if your answer then rests on memory, or ask what they would like instead."
    ),
    ToolRefusal.EXPIRED: (
        "Not run: DARE showed the user this call for approval and nobody answered. Do not "
        "call it again in this turn. Say it is still to be done and that they can "
        "ask for it again."
    ),
    ToolRefusal.NEXT_STEP: (
        "Not run: the user guides this chat one action at a time, and this reply's "
        "action has already run. Answer from what it returned."
    ),
    ToolRefusal.NOT_OFFERED: (
        "Not run: you have no tool of this name. Use only the tools you were given in "
        "this turn, or answer without one."
    ),
    ToolRefusal.CUT_OFF: (
        "Not run: your reply reached its length limit inside this call. Nothing of what "
        "you wrote in it was kept. The same call would be cut off again, so write less in "
        "one call: a shorter source, or a first part that works alone and the rest in "
        "further calls."
    ),
    ToolRefusal.UNREADABLE: (
        "Not run: the arguments of this call were not a JSON object, so nothing of what "
        "you wrote in it was kept. Write the call again."
    ),
    ToolRefusal.NEEDS_SINGLE_MODEL: (
        "Not run: several models are answering together and each would do this "
        "again, so a panel or council may not change anything in a connected "
        "service. Say what you would have done so the user can ask a single "
        "model to do it."
    ),
}


@dataclass(frozen=True)
class ProposedCall:
    """A complete call the model wants to make, before anything has run."""

    id: str
    name: str
    origin: str
    server_slug: str
    bare_name: str
    # None: what the model sent could not be read.
    arguments: Optional[Dict[str, Any]]
    round_index: int
    # The provider ran a tool of its own (web search, code) earlier in the turn.
    after_hosted_tool: bool = False
    # Names of the calls made in the turn's earlier rounds.
    earlier_calls: Tuple[str, ...] = ()
    # The held-back provider tool this call asks the user for, if it is such a call.
    asks_for: Optional[str] = None
    # Why it cannot run, whatever the policy would say.
    refusal: Optional[ToolRefusal] = None
    # The user changed the arguments before approving.
    edited: bool = False


# Put before the result of a call the user changed, so the model trusts it.
EDITED_CALL_NOTE = (
    "[The user changed this call before approving it. It ran with these arguments "
    "instead of yours: {arguments}]\n\n"
)


class ToolLoopPolicy(Protocol):
    async def opening_note(self, tools: List[Dict[str, Any]]) -> Optional[str]:
        """Standing guidance for the turn, added to the system prompt."""

    async def stop_note(
        self, called: List[str], hosted_tool_ran: bool
    ) -> Optional[str]:
        """Asked after each tool round, with the names of the turn's calls so far: a
        note for the model ends its tool use and makes it answer; None lets it
        carry on."""

    async def limit_note(self) -> Optional[str]:
        """Added to the note that the turn's tool calls are used up."""

    async def ask(self, calls: List[ProposedCall], emitter: ToolEventEmitter) -> None:
        """Puts every call of a round that needs the user's answer in front of
        them at once, before the first one is reviewed."""

    async def review(self, call: ProposedCall) -> Union[ProposedCall, ToolRefusal]:
        """The call to run, as the user may have changed it, or why it may not
        run. Waits for the user when the call needs their answer."""


class RunFreely(ToolLoopPolicy):
    """Hosts whose tools were chosen up front and that have nobody to ask."""

    async def review(self, call: ProposedCall) -> Union[ProposedCall, ToolRefusal]:
        return call
