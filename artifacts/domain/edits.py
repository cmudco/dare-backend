"""Changing a text by naming the parts to replace, instead of writing it again."""

from pydantic import BaseModel, Field

_SHOWN_CHARS = 60


class EditError(ValueError):
    """An edit that does not fit the text, in words the model can act on."""


class Edit(BaseModel):
    """Puts `new` in place of `old`. Edits apply in order: `old` must occur exactly once
    in the text that the edits before it leave."""

    old: str = Field(min_length=1)
    new: str


def apply_edits(source: str, edits: list[Edit]) -> str:
    """Apply the edits one after the other, or none of them when one does not fit."""
    for index, edit in enumerate(edits):
        # Not str.count, which skips places that overlap.
        found = sum(source.startswith(edit.old, at) for at in range(len(source)))
        if found != 1:
            raise EditError(
                f"Nothing was changed. edits.{index}: old occurs {found} times in the "
                "text that the edits before it leave, not exactly once. "
                f"It starts with {edit.old[:_SHOWN_CHARS]!r}."
            )
        source = source.replace(edit.old, edit.new)
    return source
