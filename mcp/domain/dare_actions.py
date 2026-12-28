"""What an action of the DARE MCP is, and how an endpoint of DARE's API becomes one.

An action is one call to DARE's own API, described for the model that picks it and
for the user who agrees to it. Most of that follows from the endpoint; an app's note
(``mcp.domain.ask_dare``) adds what the API cannot say.
"""

import re
from dataclasses import dataclass, field, replace
from enum import StrEnum
from string import Formatter
from typing import Any, Dict, FrozenSet, Mapping, Optional, Tuple

from mcp.domain.ask_dare import Effect, Input, Kind, Note
from mcp.domain.resources import Resource, resource_with_ids_at


@dataclass(frozen=True)
class Endpoint:
    """One method of one address, as the API describes it."""

    method: str
    # Ids in it are named after what they are: /api/files/{file_id}/tokens/.
    path: str
    # What comes after the address of its resource: {file_id}/tokens/.
    tail: str
    resource: Resource
    # The view's method that answers, such as "partial_update".
    handler: str
    # Its own description, one paragraph after the other.
    paragraphs: Tuple[str, ...]
    # The fields it takes, by name, and which of them it needs.
    takes: Mapping[str, Mapping[str, Any]]
    needs: FrozenSet[str]
    # False when the fields are only a guess of the API description.
    declares_fields: bool
    # Where the record can be read, and the fields it has there.
    record: str
    record_fields: FrozenSet[str]
    speaks_json: bool
    for_admins: bool
    flag: str

    @property
    def reads(self) -> bool:
        return self.method == "GET"

    @property
    def is_standard(self) -> bool:
        return self.handler in _STANDARD

    @property
    def words(self) -> Tuple[str, ...]:
        """The parts of its address that are no ids."""
        parts = self.tail.replace("-", "_").split("/")
        return tuple(part for part in parts if part and "{" not in part)

    @property
    def about(self) -> str:
        return self.paragraphs[0] if self.paragraphs else ""

    @property
    def called(self) -> str:
        """The words of its address and of what answers."""
        return _plain(" ".join((*self.words, self.handler)))

    @property
    def is_inside_another(self) -> bool:
        """About something its resource holds. What is about the resource itself has
        its id first, if any, and then at most one word, for what is done with it."""
        own_id = f"{{{self.resource.id_name or 'id'}}}/"
        rest = self.tail.removeprefix(own_id).count("/")
        return "{" in self.tail.removeprefix(own_id) or rest > (not self.is_standard)


@dataclass(frozen=True)
class Action:
    """One thing Ask DARE can do. ``Note`` explains the fields they share."""

    name: str
    area: str
    effect: Effect
    method: str
    path: str
    does: str
    title: str
    button: str
    inputs: Mapping[str, Input]
    words: str
    shows: Tuple[str, ...]
    record: str
    opens: str
    flag: str
    # Undo: write the fields that were sent back as they were.
    puts_back: bool
    # Nobody has noted what the API cannot say, such as a price.
    is_noted: bool
    sends: Mapping[str, Any] = field(default_factory=dict)
    implies: Mapping[str, Tuple[Mapping[str, Any], Mapping[str, Any]]] = field(
        default_factory=dict
    )
    newest_last: bool = False
    reads_as: Mapping[str, str] = field(default_factory=dict)
    flips: str = ""
    # Undo: the address of the endpoint that does the opposite.
    undone_by: str = ""
    goes_there: bool = False
    price_path: str = ""
    price_field: str = ""
    price_when: Mapping[str, str] = field(default_factory=dict)

    @property
    def reads(self) -> bool:
        return self.effect == Effect.READS

    @property
    def can_undo(self) -> bool:
        return bool(self.puts_back or self.flips or self.undone_by)

    @property
    def asks_first(self) -> bool:
        """Never run on the assistant's word alone, whatever the mode."""
        if self.reads:
            return False
        if self.effect in (Effect.SPENDS, Effect.SHARES) or not self.is_noted:
            return True
        return self.effect == Effect.CHANGES and not self.can_undo

    @property
    def path_inputs(self) -> FrozenSet[str]:
        return frozenset(_names_in(self.path))

    def schema(self) -> Dict[str, Any]:
        return {
            "type": "object",
            "properties": {name: dict(i.schema) for name, i in self.inputs.items()},
            "required": [name for name, i in self.inputs.items() if i.required],
            "additionalProperties": False,
        }


class LeftOut(StrEnum):
    """Why an endpoint is not offered."""

    BY_CHOICE = "Its app keeps it out."
    DELETES = "It deletes, or takes something away for good."
    REPLACES = "It replaces the whole record; the one that changes parts is offered."
    FILES = "It takes or gives files, not text."
    ADMINS = "Only administrators may use it."
    NEEDS_NOTE = "This part of DARE is offered only with a note."
    NO_DESCRIPTION = "It has no description. Write what it does in its docstring."
    NO_FIELDS = "The API does not say what it takes. Add @extend_schema(request=...)."
    INSIDE = "It is inside something else. Give it a row in RESOURCES, or a note."
    SAME_NAME = "Another action has its name. Give one of them a note with a name."
    BROKEN = "It could not be read; the log says why."


_TAKES_AWAY = re.compile(
    r"\b(clear(s|ed)?|delet\w+|destroy\w*|discard\w*|disconnect\w*|drop(s|ped)?|empties"
    r"|eras\w+|expir\w+|forget\w*|permanent\w*|purg\w+|remov\w+|resets?|revok\w+"
    r"|trash\w*|wip(e|es|ed|ing))\b"
)
# What only a note may offer: it reaches other people or how much Ask DARE may do.
_ONLY_NOTED = frozenset(
    "approved_tools interaction_mode is_active is_deleted is_public is_published "
    "manual_tools user".split()
)
_STANDARD = {
    "list": ("list_{things}", "The user's {things}."),
    "retrieve": ("read_{thing}", "Read one {thing}."),
    "create": ("create_{thing}", "Make a new {thing}."),
    "partial_update": ("change_{thing}", "Change a {thing}."),
}
# What the app calls things, for the name on a card.
NAME_FIELDS = ("name", "title", "label")
# Whose ids a field holds, by what DARE's API calls such fields.
_KINDS = {
    "agent": Kind.AGENT,
    "embedding": Kind.FILE,
    "file": Kind.FILE,
    "folder": Kind.FOLDER,
    "graph": Kind.GRAPH,
    "library": Kind.LIBRARY,
    "project": Kind.PROJECT,
    "prompt": Kind.PROMPT,
    "tag": Kind.TAG,
    "workflow": Kind.WORKFLOW,
}


def never_offered(endpoint: Endpoint) -> Optional[LeftOut]:
    """Why not even a note can offer it."""
    if endpoint.method == "PUT":
        return LeftOut.REPLACES
    takes_away = not endpoint.reads and _TAKES_AWAY.search(endpoint.called)
    return LeftOut.DELETES if takes_away or endpoint.method == "DELETE" else None


def why_left_out(endpoint: Endpoint) -> Optional[LeftOut]:
    """Why an endpoint nobody noted is not offered; None when it is."""
    # A lookup may speak of deleted things, but must not be called a deletion.
    said = endpoint.called if endpoint.reads else " ".join(endpoint.paragraphs).lower()
    checks = (
        (LeftOut.NEEDS_NOTE, endpoint.resource.only_noted),
        (LeftOut.DELETES, _TAKES_AWAY.search(said)),
        (LeftOut.ADMINS, endpoint.for_admins),
        (LeftOut.FILES, not endpoint.speaks_json),
        (LeftOut.INSIDE, endpoint.is_inside_another),
        (LeftOut.NO_DESCRIPTION, not (endpoint.about or endpoint.is_standard)),
        (LeftOut.NO_FIELDS, not (endpoint.reads or endpoint.declares_fields)),
    )
    return next((reason for reason, applies in checks if applies), None)


def to_action(endpoint: Endpoint, note: Optional[Note] = None) -> Action:
    """The endpoint as an action. What ``note`` leaves out follows from the API."""
    note, is_noted = note or Note(), note is not None
    effect = note.effect or _effect(endpoint)
    name, does = _standard_words(endpoint)
    inputs = _inputs(endpoint, note)
    shows = () if effect == Effect.READS else endpoint.resource.shows
    beside = endpoint.record or endpoint.path
    return Action(
        name=note.name or name,
        area=endpoint.resource.area,
        effect=effect,
        method=endpoint.method,
        path=endpoint.path,
        does=note.does or endpoint.about or does,
        title=note.title or _title(endpoint, inputs),
        button=note.button,
        inputs=inputs,
        words=note.words,
        shows=shows if note.shows is None else note.shows,
        record=endpoint.record,
        opens=note.opens or _page(endpoint, effect),
        flag=note.flag or endpoint.flag,
        puts_back=(
            _can_put_back(endpoint, inputs, is_noted)
            if note.puts_back is None
            else note.puts_back
        ),
        is_noted=is_noted,
        sends=note.sends,
        implies=note.implies,
        newest_last=note.newest_last,
        reads_as=note.reads_as,
        flips=note.flips,
        undone_by=note.undone_by and beside + note.undone_by,
        goes_there=note.goes_there,
        price_path=note.price_at and beside + note.price_at,
        price_field=note.price_field,
        price_when=note.price_when,
    )


def _names_in(template: str) -> Tuple[str, ...]:
    return tuple(name for _, name, _, _ in Formatter().parse(template) if name)


def _plain(words: str) -> str:
    return words.replace("_", " ")


def _plural(thing: str) -> str:
    return f"{thing[:-1]}ies" if thing.endswith("y") else f"{thing}s"


def _effect(endpoint: Endpoint) -> Effect:
    if endpoint.reads:
        return Effect.READS
    return Effect.ADDS if endpoint.handler == "create" else Effect.CHANGES


def _can_put_back(
    endpoint: Endpoint, inputs: Mapping[str, Input], is_noted: bool
) -> bool:
    fields = inputs.keys() - _names_in(endpoint.path)
    if endpoint.method != "PATCH" or endpoint.is_inside_another or not fields:
        return False
    # A field the record does not show could not be written back.
    return is_noted or fields <= endpoint.record_fields


def _own_word(endpoint: Endpoint) -> str:
    """What it is called; a plain view answers to "get", so its address says it."""
    is_plain = endpoint.handler == endpoint.method.lower()
    return "_".join(endpoint.words) if is_plain and endpoint.words else endpoint.handler


def _standard_words(endpoint: Endpoint) -> Tuple[str, str]:
    """A name for the model and a sentence, when nobody wrote them."""
    thing = str(endpoint.resource.thing)
    if endpoint.is_standard:
        name, does = _STANDARD[endpoint.handler]
        words = {"thing": thing, "things": _plural(thing)}
        return name.format(**words).replace(" ", "_"), does.format(**words)
    slug, word = thing.replace(" ", "_"), _own_word(endpoint)
    if endpoint.reads:
        return f"read_{slug}_{word}", ""
    return (word if slug in word else f"{word}_{slug}"), ""


def _title(endpoint: Endpoint, inputs: Mapping[str, Input]) -> str:
    """What the card says it will do; a lookup has no card."""
    if endpoint.reads:
        return ""
    thing, ids = str(endpoint.resource.thing), _names_in(endpoint.tail)
    this = f"{thing} “{{{ids[0]}}}”" if ids else _plural(thing)
    if endpoint.handler == "create":
        named = [n for n in NAME_FIELDS if n in inputs and inputs[n].required]
        return f"Create the {thing} “{{{named[0]}}}”" if named else f"Create a {thing}"
    if endpoint.is_standard:
        return f"Change the {this}"
    words = [w for w in _own_word(endpoint).split("_") if w not in thing.split()]
    return f"{' '.join(words).capitalize()}: {this}"


def _page(endpoint: Endpoint, effect: Effect) -> str:
    resource = endpoint.resource
    if effect == Effect.READS:
        return ""
    if effect == Effect.ADDS:
        own = resource.id_name if resource.id_name in resource.shows else "id"
        return resource.page.replace("{}", f"{{{own}}}")
    return resource.page.replace("{}", f"{{{resource.id_name}}}")


def _inputs(endpoint: Endpoint, note: Note) -> Dict[str, Input]:
    inputs = {name: _id_input(endpoint, name) for name in _names_in(endpoint.path)}
    if note.inputs is not None:
        noted = {name: _noted(endpoint, name, i) for name, i in note.inputs.items()}
        return {**inputs, **noted}
    taken = {
        name: _field_input(name, about, name in endpoint.needs)
        for name, about in endpoint.takes.items()
        if name not in _ONLY_NOTED and name not in inputs
    }
    return {**inputs, **taken}


def _noted(endpoint: Endpoint, name: str, noted: Input) -> Input:
    """The input as its note has it, with type and limits from the API where the note
    leaves them out."""
    if "type" in noted.schema:
        return noted
    if name not in endpoint.takes:
        raise ValueError(
            f"A note on {endpoint.method} {endpoint.path} speaks of “{name}”, but the "
            "API does not say that it takes that."
        )
    about = endpoint.takes[name]
    schema = {**about, **noted.schema}
    if noted.required and schema.get("type") == "string":
        schema.setdefault("minLength", 1)
    return replace(noted, schema=schema, kind=noted.kind or _kind(name, about))


def _id_input(endpoint: Endpoint, name: str) -> Input:
    """An id in the address, which can be of the thing that holds this one."""
    resource = resource_with_ids_at(endpoint.path.partition(f"{{{name}}}")[0])
    if resource is None:
        return Input({"type": "integer"}, required=True)
    about = f"Id from {resource.found_by}."
    schema = {"type": resource.id_type, "description": about}
    return Input(schema, kind=resource.kind, required=True)


def _field_input(name: str, about: Mapping[str, Any], required: bool) -> Input:
    label = _plain(re.sub(r"_ids?$", "", name)).capitalize()
    return Input(dict(about), label, kind=_kind(name, about), required=required)


def _kind(name: str, about: Mapping[str, Any]) -> str:
    if "integer" not in (about.get("type"), about.get("items", {}).get("type")):
        return ""
    noun = re.sub(r"_ids?$|s$", "", name.removeprefix("selected_"))
    return _KINDS.get(noun, "")
