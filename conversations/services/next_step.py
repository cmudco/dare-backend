"""The next step a model writes at the end of its reply.

The model is asked to end with one line, ``<dare-next-step>...</dare-next-step>``.
That step becomes the button under the reply and is never shown as text. The round
that ends a turn may not call tools, so the step cannot be a tool call.
"""

from typing import Dict, Optional, Tuple

from conversations.constants import MAX_NEXT_STEP_CHARS, NextActionKind

NEXT_STEP_MARKER = "<dare-next-step>"
CLOSING_MARKER = "</dare-next"
# A model may set the marked line in bold or as code.
MARKUP = " `*_"


def take_next_step(text: str) -> Tuple[str, Optional[str]]:
    """The reply without its marked steps, and the step if the reply ends with one.

    A step the model never closed was cut off, so it is no step; nothing written
    after a marked step is lost.
    """
    before, marker, rest = text.partition(NEXT_STEP_MARKER)
    if not marker:
        return text, None
    earlier, line_start, same_line = before.rpartition("\n")
    if not same_line.strip(MARKUP):
        before = earlier + line_start
    body, closed, tail = rest.partition(CLOSING_MARKER)
    if closed and "\n\n" not in body.strip():
        step = " ".join(body.split())
        tail_line, line_end, more = tail.partition("\n")
        same_line = tail_line.partition(">")[2]
        after = (same_line if same_line.strip(MARKUP) else "") + line_end + more
    else:
        step = ""
        after = rest.partition("\n")[2]
    shown_after, later_step = take_next_step(after)
    shown = "\n\n".join(part for part in (before.rstrip(), shown_after.strip()) if part)
    if shown_after.strip() or later_step:
        return shown, later_step
    return shown, step or None


def shown_while_streaming(text: str) -> str:
    """The reply so far, without a marked step that may still be on its way."""
    start = text.rfind(NEXT_STEP_MARKER)
    if start != -1 and CLOSING_MARKER not in text[start:]:
        text = text[: start + len(NEXT_STEP_MARKER)]
    shown, _ = take_next_step(text)
    for length in range(min(len(NEXT_STEP_MARKER) - 1, len(shown)), 0, -1):
        if shown.endswith(NEXT_STEP_MARKER[:length]):
            return shown[:-length].rstrip()
    return shown


def next_action(step: str, rounds_capped: bool) -> Dict[str, str]:
    """The button a finished reply gets for the step the model named."""
    kind = NextActionKind.CARRY_ON if rounds_capped else NextActionKind.NEXT_STEP
    return {"kind": kind, "step": step[:MAX_NEXT_STEP_CHARS]}
