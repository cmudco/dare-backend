"""Validation of a model-written change plan.

The model's arguments are untrusted: this turns them into a bounded list of
typed actions or a list of errors the model can read and correct.
"""

from dataclasses import dataclass
from typing import Any, List, Optional, Tuple

from assistant.constants import (
    MAX_REPLY_TOKENS,
    MIN_REPLY_TOKENS,
    PLAN_MAX_ACTIONS,
    PLAN_MAX_ITEMS,
    PLAN_NAME_MAX_LENGTH,
    PLANNED_TYPES,
    SUMMARY_MAX_LENGTH,
)
from assistant.constants import ProposalActionType as Type
from assistant.domain.agent_draft import AgentDraft, parse_agent_draft
from projects.constants import PROJECT_DESCRIPTION_MAX_LENGTH, PROJECT_NAME_MAX_LENGTH

NAMED = {
    Type.ADD_TO_FOLDER,
    Type.REMOVE_FROM_FOLDER,
    Type.ADD_TAG,
    Type.REMOVE_TAG,
    Type.CREATE_PROJECT,
    Type.ADD_TO_PROJECT,
    Type.REMOVE_FROM_PROJECT,
    Type.DELETE_PROJECT,
    Type.ADD_GRAPH_TO_CHATS,
    Type.REMOVE_GRAPH_FROM_CHATS,
    Type.CREATE_AGENT,
}
FILES_ONLY = {
    Type.ADD_TO_FOLDER,
    Type.REMOVE_FROM_FOLDER,
    Type.ADD_TAG,
    Type.REMOVE_TAG,
    Type.DELETE_FILES,
    Type.REPROCESS_FILES,
}
# Without files these make the folder or tag alone.
MAY_BE_EMPTY = {Type.ADD_TO_FOLDER, Type.ADD_TAG}
GRAPH_IN_CHATS = {Type.ADD_GRAPH_TO_CHATS, Type.REMOVE_GRAPH_FROM_CHATS}
CHATS_ONLY = {
    Type.DELETE_CONVERSATIONS,
    Type.SEARCH_FILES_IN_CHATS,
    Type.SET_MAX_TOKENS,
    *GRAPH_IN_CHATS,
}
PROJECT_MEMBERSHIP = {Type.ADD_TO_PROJECT, Type.REMOVE_FROM_PROJECT}
PROJECT_NAMED = {
    Type.CREATE_PROJECT,
    Type.ADD_TO_PROJECT,
    Type.REMOVE_FROM_PROJECT,
    Type.DELETE_PROJECT,
}


@dataclass(frozen=True)
class PlannedAction:
    type: str
    name: str
    description: str
    file_ids: Tuple[int, ...]
    conversation_ids: Tuple[str, ...]
    agent: Optional[AgentDraft] = None
    max_tokens: Optional[int] = None


@dataclass(frozen=True)
class ChangePlan:
    summary: str
    actions: Tuple[PlannedAction, ...]

    @property
    def file_ids(self) -> frozenset:
        return frozenset(i for action in self.actions for i in action.file_ids)

    @property
    def conversation_ids(self) -> frozenset:
        return frozenset(i for action in self.actions for i in action.conversation_ids)


def parse_change_plan(arguments: dict) -> Tuple[ChangePlan, List[str]]:
    errors: List[str] = []
    raw = arguments.get("actions")
    actions: List[PlannedAction] = []
    if not isinstance(raw, list) or not raw:
        errors.append("`actions` must be a non-empty list.")
    elif len(raw) > PLAN_MAX_ACTIONS:
        errors.append(f"At most {PLAN_MAX_ACTIONS} actions per plan.")
    else:
        for index, entry in enumerate(raw, start=1):
            action = _action(entry, f"Action {index}", errors)
            if action is not None:
                actions.append(action)
    summary = str(arguments.get("summary") or "").strip()[:SUMMARY_MAX_LENGTH]
    return ChangePlan(summary=summary, actions=tuple(actions)), errors


def _action(entry: Any, label: str, errors: List[str]) -> Optional[PlannedAction]:
    if not isinstance(entry, dict):
        errors.append(f"{label} must be an object.")
        return None
    kind = entry.get("type")
    if kind not in PLANNED_TYPES:
        errors.append(f"{label} has unknown type {kind!r}.")
        return None
    label = f"{label} ({kind})"
    name = str(entry.get("name") or "").strip()
    max_name = (
        PROJECT_NAME_MAX_LENGTH if kind in PROJECT_NAMED else PLAN_NAME_MAX_LENGTH
    )
    if kind in NAMED and not 0 < len(name) <= max_name:
        errors.append(f"{label} needs a name of 1-{max_name} characters.")
        return None
    file_ids = _ids(entry.get("file_ids"), int, f"{label} file_ids", errors)
    conversation_ids = _ids(
        entry.get("conversation_ids"), str, f"{label} conversation_ids", errors
    )
    if file_ids is None or conversation_ids is None:
        return None
    if kind in FILES_ONLY and (
        conversation_ids or not (file_ids or kind in MAY_BE_EMPTY)
    ):
        errors.append(f"{label} needs file_ids and no conversation_ids.")
        return None
    if kind in PROJECT_MEMBERSHIP and not (file_ids or conversation_ids):
        errors.append(f"{label} needs file_ids or conversation_ids.")
        return None
    if kind in CHATS_ONLY and (not conversation_ids or file_ids):
        errors.append(f"{label} needs conversation_ids and no file_ids.")
        return None
    if kind in (Type.CREATE_PROJECT, Type.DELETE_PROJECT) and (
        file_ids or conversation_ids
    ):
        errors.append(f"{label} takes only a name.")
        return None
    if kind == Type.CREATE_AGENT:
        if file_ids or conversation_ids:
            errors.append(f"{label} takes a name and an agent, no ids.")
            return None
        agent = parse_agent_draft(entry.get("agent"), label, errors)
        if agent is None:
            return None
        return PlannedAction(
            type=kind,
            name=name,
            description=agent.description,
            file_ids=(),
            conversation_ids=(),
            agent=agent,
        )
    max_tokens = None
    if kind == Type.SET_MAX_TOKENS:
        max_tokens = entry.get("max_tokens")
        if (
            type(max_tokens) is not int
            or not MIN_REPLY_TOKENS <= max_tokens <= MAX_REPLY_TOKENS
        ):
            errors.append(
                f"{label} needs max_tokens from {MIN_REPLY_TOKENS} to {MAX_REPLY_TOKENS}."
            )
            return None
    description = ""
    if kind == Type.CREATE_PROJECT:
        description = str(entry.get("description") or "").strip()
        description = description[:PROJECT_DESCRIPTION_MAX_LENGTH]
    return PlannedAction(
        type=kind,
        name=name if kind in NAMED else "",
        description=description,
        file_ids=file_ids,
        conversation_ids=conversation_ids,
        max_tokens=max_tokens,
    )


def _ids(raw: Any, kind: type, label: str, errors: List[str]):
    if raw is None:
        return ()
    if not isinstance(raw, list):
        errors.append(f"{label} must be a list.")
        return None
    if len(raw) > PLAN_MAX_ITEMS:
        errors.append(f"{label} has more than {PLAN_MAX_ITEMS} ids.")
        return None
    if not all(type(item) is kind and item != "" for item in raw):
        errors.append(f"{label} must contain only {kind.__name__} ids.")
        return None
    return tuple(dict.fromkeys(raw))
