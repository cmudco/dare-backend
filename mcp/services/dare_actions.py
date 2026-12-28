"""The DARE MCP: finds, prepares, runs and undoes the actions in the catalog.

Callers ask the user before they run a prepared action that changes something;
this module runs what it is told to.
"""

import json
from dataclasses import dataclass
from string import Formatter
from typing import Any, Dict, Iterable, List, Mapping, Optional

from django.core.exceptions import ValidationError
from django.db.models import Q
from jsonschema import Draft202012Validator

from agents.models import Agent
from conversations.constants import ConversationSource, SenderType
from conversations.models import LLM, Conversation, EnsemblePreset, Message
from feature_flags.services import resolve_flags_for_user
from files.models import File, Folder, Tag
from files.services.trash_service import deleted_files
from knowledge_graph.models import KnowledgeGraph
from libraries.models import SharedLibrary
from mcp.domain.action_search import best_matches
from mcp.domain.ask_dare import Effect, Input, Kind
from mcp.domain.dare_actions import NAME_FIELDS, Action
from mcp.domain.resources import SHARED_AS
from mcp.services.action_catalog import catalog
from mcp.services.dare_api import ApiRefused, call_api
from memory.services.api_service import MemoryNotFound, get_item
from projects.models import PersonalProject
from prompts.models import Prompt, PublishedPrompt
from sharing.services.sharing_service import SharingService
from workflows.constants import WorkflowKind
from workflows.models import Workflow

SEARCH_RESULTS = 8
# Where the model used last is looked for.
LATEST_CHATS = 10
# What one answer may add to the model's context.
ANSWER_MAX_CHARS = 12_000
ROW_MAX_CHARS = 2_000
NAMES_ON_CARD = 6
DETAIL_MAX_CHARS = 4_000


class ActionInvalid(Exception):
    """The action or its inputs cannot be used; the message helps the model fix it."""


@dataclass(frozen=True)
class Detail:
    label: str
    value: str


@dataclass(frozen=True)
class Prepared:
    """An action that can run, and what the user is told about it."""

    action: Action
    arguments: Dict[str, Any]
    title: str
    details: List[Detail]
    price_usd: Optional[float]
    # It changes something that is published or shared.
    seen_by_others: bool

    @property
    def effect(self) -> Effect:
        """A question that waits in a message box changes nothing that exists."""
        only_asks = _only_asks(self.action, self.arguments)
        return Effect.ADDS if only_asks else self.action.effect

    @property
    def can_undo(self) -> bool:
        return self.action.can_undo and not _only_asks(self.action, self.arguments)


@dataclass(frozen=True)
class Outcome:
    result: Any
    page: str
    # The fields undo writes back, and what they were set to; empty when the
    # action has none.
    before: Dict[str, Any]
    after: Dict[str, Any]
    # What did not work out, for the card.
    notes: List[str]


def available_actions(user) -> Dict[str, Action]:
    flags = resolve_flags_for_user(user)
    return {
        name: action
        for name, action in catalog().actions.items()
        if not action.flag or flags.get(action.flag)
    }


def search_actions(user, query: str) -> Dict[str, Any]:
    actions = list(available_actions(user).values())
    names: Dict[str, List[str]] = {}
    for action in actions:
        names.setdefault(action.area, []).append(action.name)
    return {
        "actions": [
            {
                "name": action.name,
                "does": action.does,
                "effect": action.effect.value,
                "inputs": action.schema(),
            }
            for action in best_matches(query, actions, SEARCH_RESULTS)
        ],
        "every_action": names,
    }


def prepare(user, name: str, arguments: Dict[str, Any]) -> Prepared:
    action = available_actions(user).get(name)
    if action is None:
        raise ActionInvalid(
            f"There is no action “{name}”. Use a name from search_actions."
        )
    _check_inputs(action, arguments)
    arguments = {**_usual(user, action, arguments), **arguments}
    names = _names_behind_ids(user, action, arguments)
    _check_flip(user, action, arguments)
    shown = {
        key: names[key] if key in names else _as_shown(action.inputs[key], value)
        for key, value in arguments.items()
    }
    details = _details(action, arguments, shown)
    if not (action.is_noted or action.reads):
        details = [Detail("What it does", action.does), *details]
    return Prepared(
        action=action,
        arguments=arguments,
        title=action.title.format_map(shown),
        details=details,
        price_usd=price_now(user, name, arguments) if action.price_path else None,
        seen_by_others=_is_seen_by_others(user, action, arguments),
    )


def _as_shown(spec: Input, value: Any) -> str:
    return spec.names[value] if spec.names else str(value)


def _check_inputs(action: Action, arguments: Dict[str, Any]) -> None:
    problems = [
        f"{'.'.join(map(str, error.path)) or 'inputs'}: {error.message}"
        for error in Draft202012Validator(action.schema()).iter_errors(arguments)
    ]
    if problems:
        raise ActionInvalid(f"{action.name}: {'; '.join(problems)}")
    wanted = action.needs_one_of
    if wanted and not any(arguments.get(name) for name in wanted):
        raise ActionInvalid(f"{action.name}: fill in {' or '.join(wanted)}.")
    if action.puts_back and arguments.keys() <= action.path_inputs:
        raise ActionInvalid(f"{action.name}: say what should change.")


def _usual(user, action: Action, arguments: Dict[str, Any]) -> Dict[str, Any]:
    """The model used last, where one is wanted and none was named. A project
    brings its own."""
    wanted = [name for name, spec in action.inputs.items() if spec.usual]
    if not wanted or "project" in arguments:
        return {}
    latest = Conversation.active_objects.filter(
        user=user, source=ConversationSource.DARE
    ).order_by("-updated_at")[:LATEST_CHATS]
    answer = (
        Message.active_objects.filter(
            Q(llm__isnull=False) | Q(litellm_model_name__isnull=False),
            conversation__in=list(latest),
            sender_type=SenderType.AI_ASSISTANT,
        )
        .select_related("llm")
        .order_by("-id")
        .first()
    )
    # A model reached through the user's own gateway cannot be picked by its id.
    if not answer or answer.litellm_model_name or not answer.llm:
        return {}
    return dict.fromkeys(wanted, answer.llm_id) if answer.llm.is_active else {}


def _only_asks(action: Action, arguments: Dict[str, Any]) -> bool:
    given = arguments.keys() - action.path_inputs
    return bool(given) and all(action.inputs[name].for_page for name in given)


def _check_flip(user, action: Action, arguments: Dict[str, Any]) -> None:
    if not action.flips:
        return
    now = _record(user, action, arguments)[action.flips]
    if now == arguments[action.flips]:
        raise ActionInvalid("It is already set that way, so there is nothing to do.")


def _is_seen_by_others(user, action: Action, arguments: Dict[str, Any]) -> bool:
    """Whether what the action changes is published or shared. The one switch
    that is no publishing, a chat's favorite mark, only its owner sees."""
    if action.effect != Effect.CHANGES or action.flips:
        return False
    if _only_asks(action, arguments):
        return False
    for name in action.path_inputs:
        shared_as = SHARED_AS.get(action.inputs[name].kind)
        if shared_as is None:
            continue
        shares = SharingService.get_recipients(shared_as, str(arguments[name]), user)
        record = _record(user, action, arguments)
        return bool(
            record.get("is_published") or record.get("isPublished") or shares.exists()
        )
    return False


def price_now(user, name: str, arguments: Dict[str, Any]) -> float:
    """What the action would cost, in US dollars. Raises ApiRefused when that
    cannot be told."""
    action = _known(name)
    field = next(
        (other for key, other in action.price_when.items() if arguments.get(key)),
        action.price_field,
    )
    found = _at(call_api(user, "GET", action.price_path.format_map(arguments)), field)
    if found is None:
        raise ApiRefused(
            "What this costs is not known right now, so it cannot be offered. The user "
            "can check on the page itself."
        )
    return float(found)


# --- Names behind ids --------------------------------------------------------


def _by_id(rows, field: str = "name") -> Dict[Any, str]:
    return dict(rows.values_list("pk", field))


def _memories(user, ids) -> Dict[str, str]:
    found = {}
    for memory_id in ids:
        try:
            found[memory_id] = get_item(user, memory_id)["content"]
        except (MemoryNotFound, ValidationError):  # an unknown id, or no id at all
            continue
    return found


_NAMES = {
    Kind.MEMORY: _memories,
    Kind.CHAT: lambda user, ids: dict(
        Conversation.active_objects.filter(
            user=user, source=ConversationSource.DARE, conversation_id__in=ids
        ).values_list("conversation_id", "title")
    ),
    Kind.FILE: lambda user, ids: _by_id(
        File.active_objects.filter(user=user, is_media=False, pk__in=ids)
    ),
    Kind.DELETED_FILE: lambda user, ids: _by_id(deleted_files(user).filter(pk__in=ids)),
    Kind.FOLDER: lambda user, ids: _by_id(Folder.objects.filter(user=user, pk__in=ids)),
    Kind.TAG: lambda user, ids: _by_id(
        Tag.objects.filter(user=user, pk__in=ids), "label"
    ),
    Kind.GRAPH: lambda user, ids: _by_id(
        KnowledgeGraph.objects.filter(user=user, pk__in=ids)
    ),
    Kind.PROJECT: lambda user, ids: _by_id(
        PersonalProject.active_objects.filter(user=user, pk__in=ids)
    ),
    Kind.PROMPT: lambda user, ids: _by_id(
        Prompt.active_objects.filter(user=user, pk__in=ids), "title"
    ),
    Kind.LIBRARY_PROMPT: lambda user, ids: _by_id(
        PublishedPrompt.active_objects.filter(pk__in=ids), "prompt__title"
    ),
    Kind.AGENT: lambda user, ids: _by_id(
        Agent.active_objects.filter(user=user, pk__in=ids)
    ),
    Kind.WORKFLOW: lambda user, ids: {
        workflow.pk: workflow.title
        for workflow in Workflow.active_objects.filter(
            user=user, kind=WorkflowKind.USER, pk__in=ids
        )
    },
    Kind.BRIEF: lambda user, ids: _by_id(
        EnsemblePreset.active_objects.filter(user=user, pk__in=ids)
    ),
    Kind.MODEL: lambda user, ids: _by_id(
        LLM.objects.filter(is_active=True, pk__in=ids)
    ),
    Kind.LIBRARY: lambda user, ids: _by_id(
        SharedLibrary.active_objects.filter(pk__in=ids)
    ),
}


def _names_behind_ids(user, action: Action, arguments) -> Dict[str, str]:
    """The names behind the ids given, by input. An id that is not the user's
    own is refused here, before anything is offered to them."""
    names = {}
    for key, value in arguments.items():
        kind = action.inputs[key].kind
        if not kind:
            if not action.reads and f"{{{key}}}" in action.record:
                names[key] = _name_in(_record(user, action, arguments))
            continue
        ids = value if isinstance(value, list) else [value]
        found = _NAMES[kind](user, ids)
        unknown = [i for i in ids if i not in found]
        if unknown:
            raise ActionInvalid(
                f"{key}: the user has no {kind} with id "
                f"{', '.join(map(str, unknown))}. Look the ids up first."
            )
        titles = [found[i] or "Untitled" for i in ids]
        more = len(titles) - NAMES_ON_CARD
        names[key] = ", ".join(titles[:NAMES_ON_CARD]) + (
            f" and {more} more" if more > 0 else ""
        )
    return names


def _name_in(record: Mapping[str, Any]) -> str:
    return next((str(record[f]) for f in NAME_FIELDS if record.get(f)), "Untitled")


def _details(action: Action, arguments, shown: Mapping[str, str]) -> List[Detail]:
    in_title = {name for _, name, _, _ in Formatter().parse(action.title) if name}
    details = []
    for key, spec in action.inputs.items():
        if key not in arguments or not spec.label or key in in_title:
            continue
        value = arguments[key]
        # Something new has its switches off anyway; turning one off is news.
        if value is False and action.effect in (Effect.ADDS, Effect.SPENDS):
            continue
        if isinstance(value, bool):
            text = "On" if value else "Off"
        elif isinstance(value, list) and not spec.kind:
            text = ", ".join(map(str, value))
        else:
            text = shown[key]
        details.append(Detail(spec.label, text[:DETAIL_MAX_CHARS] or "None"))
    return details


# --- Running -----------------------------------------------------------------


def _known(name: str) -> Action:
    actions = catalog().actions
    if name not in actions:
        raise ApiRefused("DARE can no longer do this from here.")
    return actions[name]


def run(user, name: str, arguments: Dict[str, Any]) -> Outcome:
    """Run a prepared action. Raises ApiRefused with nothing changed."""
    action = _known(name)
    sent = {
        key: value
        for key, value in arguments.items()
        if key not in action.path_inputs and not action.inputs[key].for_page
    }
    before = _undoable_fields(user, action, arguments, sent)
    if action.flips and before[action.flips] == arguments[action.flips]:
        raise ApiRefused("It is already set that way.")
    if action.flips:
        sent.pop(action.flips)
    # What was asked for wins over what would follow from it.
    sent = {**_implied(action, arguments), **sent, **action.sends}
    data = call_api(
        user,
        action.method,
        action.path.format_map(arguments),
        **{"query" if action.method == "GET" else "body": sent},
    )
    return Outcome(
        result=_trimmed(data, action),
        page=_page(action, arguments, data),
        before=before,
        after=_undoable_fields(user, action, arguments, sent),
        notes=_not_reached(data),
    )


def undo(
    user,
    name: str,
    arguments: Dict[str, Any],
    before: Dict[str, Any],
    after: Dict[str, Any],
) -> None:
    """Put back what ``run`` changed, unless it was changed again since. Raises
    ApiRefused."""
    action = _known(name)
    if action.undone_by:
        call_api(user, "POST", action.undone_by.format_map(arguments))
        return
    if _fields(user, action, arguments, after) != after:
        raise ApiRefused(
            "It was changed again since, so undoing this would lose that change."
        )
    path = action.path.format_map(arguments)
    call_api(user, action.method, path, body={} if action.flips else before)


def _not_reached(data: Any) -> List[str]:
    """Who a share did not reach. Raises ApiRefused when it reached nobody."""
    failed = data.get("failed") if isinstance(data, dict) else None
    if not failed:
        return []
    notes = [f"{person['email']}: {person['reason']}" for person in failed]
    if not data["shared"]:
        raise ApiRefused(" ".join(notes))
    return notes


def _implied(action: Action, arguments: Dict[str, Any]) -> Dict[str, Any]:
    found: Dict[str, Any] = {}
    for key, (filled, emptied) in action.implies.items():
        if key in arguments:
            found.update(filled if arguments[key] else emptied)
    return found


def _undoable_fields(user, action: Action, arguments, sent) -> Dict[str, Any]:
    """The fields undo writes back, as they are now."""
    if action.flips:
        return _fields(user, action, arguments, [action.flips])
    if action.puts_back:
        return _fields(user, action, arguments, {**sent, **_implied(action, arguments)})
    return {}


def _fields(user, action: Action, arguments, names: Iterable[str]) -> Dict[str, Any]:
    record = _record(user, action, arguments)
    return {name: _at(record, action.reads_as.get(name, name)) for name in names}


def _record(user, action: Action, arguments) -> Dict[str, Any]:
    return call_api(user, "GET", (action.record or action.path).format_map(arguments))


def _at(record: Any, path: str) -> Any:
    """The value at a dotted path; None once a part of it is empty."""
    for part in path.split("."):
        if record is None:
            return None
        record = record[part]
    return record


def _page(action: Action, arguments, data) -> str:
    known = {**arguments, **(data if isinstance(data, dict) else {})}
    needed = {name for _, name, _, _ in Formatter().parse(action.opens) if name}
    return action.opens.format_map(known) if needed <= known.keys() else ""


# --- What the model gets back ------------------------------------------------


def _trimmed(data: Any, action: Action) -> Any:
    if isinstance(data, dict) and isinstance(data.get("results"), list):
        data = data["results"]
    if not isinstance(data, list):
        return _cut(_picked(data, action), ANSWER_MAX_CHARS)
    rows = data[::-1] if action.newest_last else data
    kept, room = [], ANSWER_MAX_CHARS
    for row in rows:
        row = _cut(_picked(row, action), ROW_MAX_CHARS)
        room -= len(json.dumps(row))
        if room < 0:
            break
        kept.append(row)
    return {
        "total": len(data),
        "shown": len(kept),
        "items": kept[::-1] if action.newest_last else kept,
    }


def _picked(row: Any, action: Action) -> Any:
    if not action.shows or not isinstance(row, dict):
        return row
    return {key: row[key] for key in action.shows if key in row}


def _cut(value: Any, room: int) -> Any:
    text = json.dumps(value, ensure_ascii=False)
    if len(text) <= room:
        return value
    return f"{text[:room]}… (cut, {len(text) - room} more characters)"
