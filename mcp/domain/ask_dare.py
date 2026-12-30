"""What an app may note about its endpoints for Ask DARE.

Ask DARE reads DARE's API description by itself, so an endpoint needs no note to
be offered. A note says what that description cannot: better words, the text of
the card, a price, who else is affected. A view lists its notes by the name of
the method that answers::

    ask_dare = {"clone_workflow": Note(name="copy_workflow", title="Copy “{workflow_id}”")}
"""

from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, Dict, Mapping, Optional, Tuple


class Effect(StrEnum):
    """What running an action does to the user."""

    READS = "reads"
    # Makes something new and touches nothing that exists.
    ADDS = "adds"
    CHANGES = "changes"
    SPENDS = "spends"
    SHARES = "shares"


class Kind(StrEnum):
    """Whose id an input holds: checked as the user's own and shown by name."""

    CHAT = "chat"
    FILE = "file"
    DELETED_FILE = "deleted file"
    FOLDER = "folder"
    TAG = "tag"
    GRAPH = "knowledge graph"
    PROJECT = "project"
    PROMPT = "prompt"
    LIBRARY_PROMPT = "library prompt"
    AGENT = "agent"
    WORKFLOW = "workflow"
    BRIEF = "panel brief"
    LIBRARY = "shared library"
    MODEL = "model"
    MEMORY = "memory"


# The kinds whose ids are texts.
TEXT_IDS = (Kind.CHAT, Kind.MEMORY)


@dataclass(frozen=True)
class Input:
    """One input of an action. Without a type, the API's own description of the
    field supplies it and its limits."""

    schema: Mapping[str, Any]
    # Its name on the card; without one it stays off.
    label: str = ""
    kind: str = ""
    required: bool = False
    # For the page the action opens, not for the API.
    for_page: bool = False
    # Left out, it is what the user used last.
    usual: bool = False
    # What the app calls a value, where that is not the value itself.
    names: Mapping[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class Note:
    """Everything here is optional; what is left out follows from the API."""

    # What the model calls it. Saved cards keep this name, so it stays.
    name: str = ""
    # For the model: what it does and when to use it.
    does: str = ""
    # Other words people use for it.
    words: str = ""
    effect: Optional[Effect] = None
    # For the card; {input} is replaced by the value, or by the name behind an id.
    title: str = ""
    button: str = "Apply"
    # For the card too: how far it reaches, when its title does not say.
    notice: str = ""
    # Which inputs it takes besides the id in its address; None is all of them.
    inputs: Optional[Mapping[str, Input]] = None
    # Inputs of which at least one must be filled.
    needs_one_of: Tuple[str, ...] = ()
    # Body fields that never vary, and those that follow from an input: what
    # follows when it is filled, what follows when it is emptied.
    sends: Mapping[str, Any] = field(default_factory=dict)
    implies: Mapping[str, Tuple[Mapping[str, Any], Mapping[str, Any]]] = field(
        default_factory=dict
    )
    # Fields of the API's answer the model gets.
    shows: Optional[Tuple[str, ...]] = None
    # The end of a long list matters more than its start.
    newest_last: bool = False
    # Whether undo can write the fields back as they were; None follows the API.
    puts_back: Optional[bool] = None
    # Where the record holds a field under another name than it is written by.
    reads_as: Mapping[str, str] = field(default_factory=dict)
    # The endpoint flips this field; the input of the same name says which way.
    flips: str = ""
    # Undo: the last part of the address of the endpoint that does the opposite.
    undone_by: str = ""
    opens: str = ""
    # The page it opens is the point of it, so pressing its button goes there.
    goes_there: bool = False
    # Where the price is read before asking: the last part of that address, the
    # field in its answer, and the field instead when an input is on.
    price_at: str = ""
    price_field: str = ""
    price_when: Mapping[str, str] = field(default_factory=dict)
    # A feature the view itself does not check.
    flag: str = ""


# An endpoint Ask DARE leaves alone.
NOT_OFFERED = None


def told(about: str, label: str = "", **options) -> Input:
    """An input whose type and limits the API describes."""
    return Input({"description": about}, label, **options)


def text(about: str, label: str = "", *, max_length: int = 0, **options) -> Input:
    schema: Dict[str, Any] = {"type": "string", "description": about}
    if options.get("required"):
        schema["minLength"] = 1
    if max_length:
        schema["maxLength"] = max_length
    return Input(schema, label, **options)


def switch(about: str, label: str = "", **options) -> Input:
    return Input({"type": "boolean", "description": about}, label, **options)


def number(about: str, label: str, low: float, high: float, *, whole=True) -> Input:
    kind = "integer" if whole else "number"
    return Input(
        {"type": kind, "minimum": low, "maximum": high, "description": about}, label
    )


def choice(about: str, label: str, options: Tuple[str, ...], **more) -> Input:
    return Input(
        {"type": "string", "enum": list(options), "description": about}, label, **more
    )


def one(kind: Kind, about: str = "", label: str = "", *, required=True) -> Input:
    schema = {
        "type": "string" if kind in TEXT_IDS else "integer",
        "description": about or f"Id of the user's {kind}.",
    }
    return Input(schema, label, kind=kind, required=required)


def many(kind: Kind, about: str, label: str, *, required=False, limit=100) -> Input:
    schema = {
        "type": "array",
        "items": {"type": "string" if kind in TEXT_IDS else "integer"},
        "maxItems": limit,
        "description": about,
    }
    if required:
        schema["minItems"] = 1
    return Input(schema, label, kind=kind, required=required)
