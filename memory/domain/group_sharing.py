"""Rules for offering a personal memory to a group."""

from enum import Enum
from typing import Iterable, Optional

from memory.constants import MemoryState, Sensitivity
from memory.domain.guards import inspect_write


class ShareRefusal(str, Enum):
    NOT_ACTIVE = "not_active"
    SENSITIVE = "sensitive"
    CREDENTIAL = "credential"
    OVERRIDE = "override"


def share_refusal(state: str, sensitivity: str, text: str) -> Optional[ShareRefusal]:
    """Why this memory may not be shared with a group, or None if it may."""
    if state != MemoryState.ACTIVE:
        return ShareRefusal.NOT_ACTIVE
    if sensitivity != Sensitivity.NONE:
        return ShareRefusal.SENSITIVE
    policy = inspect_write(text)
    if policy.credential:
        return ShareRefusal.CREDENTIAL
    if policy.override:
        return ShareRefusal.OVERRIDE
    return None


def is_stale(
    *,
    proposed_text: str,
    current_text: str,
    current_state: str,
    current_sensitivity: str,
    proposer_in_group: bool,
) -> bool:
    """Whether approving now would share something the person did not offer."""
    return (
        current_text != proposed_text
        or not proposer_in_group
        or share_refusal(current_state, current_sensitivity, current_text) is not None
    )


def format_group_memories(texts: Iterable[str]) -> str:
    """One line per memory; another person's wording cannot open or close a tag."""
    lines = []
    for text in texts:
        flat = " ".join(text.split()).replace("<", "&lt;").replace(">", "&gt;")
        lines.append(f"- {flat}")
    return "\n".join(lines)
