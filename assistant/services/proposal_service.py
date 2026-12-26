"""Change proposals: recorded by the assistant, applied and undone by the user.

The assistant can only *propose*. Applying, undoing, discarding and restoring
are separate user requests; each action can go back and forth any number of
times because undo reverts exactly what the last apply journaled.
"""

from dataclasses import asdict
from typing import Any, Dict, Iterable, List, Optional

from django.db import transaction
from django.utils import timezone

from assistant.constants import SUMMARY_MAX_LENGTH, ProposalActionStatus
from assistant.constants import ProposalActionType as Type
from assistant.constants import ProposalStatus
from assistant.domain.change_plan import (
    GRAPH_IN_CHATS,
    PlannedAction,
    parse_change_plan,
)
from assistant.models import AssistantProposal
from assistant.services.agent_builder import (
    ModelChoiceInvalid,
    choose_model,
    draft_errors,
    model_roster,
    stored_agent,
)
from assistant.services.proposal_actions import (
    HANDLERS,
    find_folder,
    find_graph,
    find_project,
    find_tag,
    live_chats,
    live_files,
)
from feature_flags.constants import ENABLE_RAG
from feature_flags.services import is_flag_enabled_for_user
from files.models import Tag
from knowledge_graph.models import KnowledgeGraph
from mcp.services.dare_actions import ActionInvalid, Prepared, prepare, run
from mcp.services.dare_api import ApiRefused
from users.constants import InteractionMode

MANUAL_CHANGES_ERROR = (
    "The user works in Manual mode, so you cannot prepare changes. Tell them how "
    "to do it themselves, one step at a time."
)


class ProposalNotFound(Exception):
    pass


class ProposalConflict(Exception):
    """The request does not fit the proposal's current state."""


_EXISTING_TARGET = {
    Type.REMOVE_FROM_FOLDER: ("folder", find_folder),
    Type.REMOVE_TAG: ("tag", find_tag),
    Type.REMOVE_FROM_PROJECT: ("project", find_project),
    Type.DELETE_PROJECT: ("project", find_project),
    Type.ADD_GRAPH_TO_CHATS: ("knowledge graph", find_graph),
    Type.REMOVE_GRAPH_FROM_CHATS: ("knowledge graph", find_graph),
}
_NEW_TARGET = {
    Type.ADD_TO_FOLDER: find_folder,
    Type.ADD_TAG: find_tag,
    Type.ADD_TO_PROJECT: find_project,
    Type.CREATE_PROJECT: find_project,
}


def propose_changes(user, arguments: Dict[str, Any]) -> Dict[str, Any]:
    """Validate the model's plan against the user's data and record it."""
    plan, errors = parse_change_plan(arguments)
    if errors:
        return {"success": False, "error": " ".join(errors)}
    file_names = dict(live_files(user, plan.file_ids).values_list("id", "name"))
    chat_titles = dict(
        live_chats(user, plan.conversation_ids).values_list("conversation_id", "title")
    )
    # The model catalogue may probe a LiteLLM gateway, so it is read only when needed.
    roster = model_roster(user) if any(action.agent for action in plan.actions) else {}
    errors = _reference_errors(user, plan.actions, file_names, chat_titles, roster)
    if errors:
        return {"success": False, "error": " ".join(errors)}
    actions = [
        _stored(index, action, user, file_names, chat_titles, roster)
        for index, action in enumerate(plan.actions, start=1)
    ]
    proposal = AssistantProposal.active_objects.create(
        user=user,
        summary=plan.summary or "Proposed changes",
        plan={"actions": actions},
    )
    return {
        "success": True,
        "proposal_id": proposal.id,
        "actions": len(actions),
        "deletes": sum(action["type"].startswith("delete") for action in actions),
    }


@transaction.atomic
def propose_in_mode(user, arguments: Dict[str, Any], mode: str) -> Dict[str, Any]:
    """``mode`` decides what a plan of changes becomes: refused in Manual, a
    card to review in Augmented, applied in Automated as far as it can be undone."""
    if mode == InteractionMode.MANUAL:
        return {"success": False, "error": MANUAL_CHANGES_ERROR}
    result = propose_changes(user, arguments)
    if mode == InteractionMode.AUTOMATED and result["success"]:
        result["applied"] = _apply_undoable(user, result["proposal_id"])
    return result


def _apply_undoable(user, proposal_id: int) -> bool:
    """Apply what the user can take back; the rest waits on the card. Returns
    whether that was everything."""
    actions = _locked(user, proposal_id).plan["actions"]
    undoable = [action["id"] for action in actions if action["can_undo"]]
    if undoable:
        apply_actions(user, proposal_id, undoable)
    return len(undoable) == len(actions)


def run_action(user, arguments: Dict[str, Any], mode: str) -> Dict[str, Any]:
    """Run an action of the DARE MCP as ``mode`` allows. One that reads answers
    at once; any other is a card, applied already only in Automated and only
    when the user can take it back or lose nothing by it."""
    try:
        prepared = prepare(
            user, str(arguments.get("name")), arguments.get("inputs") or {}
        )
        if prepared.action.reads:
            answer = run(user, prepared.action.name, prepared.arguments).result
            return {"success": True, "answer": answer}
        if mode == InteractionMode.MANUAL:
            return {"success": False, "error": MANUAL_CHANGES_ERROR}
        applies_now = mode == InteractionMode.AUTOMATED and not prepared.asks_first
        return _card(user, prepared, applies_now)
    except (ActionInvalid, ApiRefused) as problem:
        return {"success": False, "error": str(problem)}


@transaction.atomic
def _card(user, prepared: Prepared, applies_now: bool) -> Dict[str, Any]:
    proposal = AssistantProposal.active_objects.create(
        user=user,
        summary=prepared.title[:SUMMARY_MAX_LENGTH],
        plan={"actions": [_stored_run(prepared)]},
    )
    result = {"success": True, "proposal_id": proposal.id, "card": prepared.title}
    if not applies_now:
        return {
            **result,
            "applied": False,
            "waits_for_button": prepared.action.button,
            "price_usd": prepared.price_usd,
        }
    action = apply_actions(user, proposal.id).plan["actions"][0]
    if action["status"] != ProposalActionStatus.APPLIED:
        raise ApiRefused(action["notes"][0])
    return {
        **result,
        "applied": True,
        "result": action["run"]["result"],
        "notes": action["notes"],
    }


def _stored_run(prepared: Prepared) -> Dict[str, Any]:
    action = prepared.action
    return {
        "id": "1",
        "type": Type.RUN_ACTION,
        "name": prepared.title,
        "is_new": False,
        "description": "",
        "agent": None,
        "max_tokens": None,
        "can_undo": action.can_undo,
        "files": [],
        "conversations": [],
        "status": ProposalActionStatus.PENDING,
        "notes": [],
        "journal": None,
        "run": {
            "action": action.name,
            "inputs": prepared.arguments,
            "area": action.area,
            "effect": action.effect.value,
            "button": action.button,
            "details": [asdict(detail) for detail in prepared.details],
            "price_usd": prepared.price_usd,
            "seen_by_others": prepared.seen_by_others,
            "question": prepared.arguments.get("question", ""),
            "goes_there": action.goes_there,
            "page": "",
            "result": None,
        },
    }


def _reference_errors(user, actions, file_names, chat_titles, roster) -> List[str]:
    errors = []
    unknown_files = sorted({i for a in actions for i in a.file_ids} - file_names.keys())
    if unknown_files:
        errors.append(
            f"Unknown file ids {unknown_files}. Use only ids from list_my_files."
        )
    unknown_chats = sorted(
        {i for a in actions for i in a.conversation_ids} - chat_titles.keys()
    )
    if unknown_chats:
        errors.append(
            f"Unknown conversation ids {unknown_chats}. "
            "Use only ids from list_my_conversations."
        )
    for action in actions:
        if action.type in _EXISTING_TARGET:
            noun, find = _EXISTING_TARGET[action.type]
            if find(user, action.name) is None:
                errors.append(f'There is no {noun} named "{action.name}".')
        if action.type == Type.CREATE_PROJECT and find_project(user, action.name):
            errors.append(
                f'A project named "{action.name}" already exists; '
                "use add_to_project instead."
            )
        if (
            action.type == Type.ADD_TAG
            and find_tag(user, action.name) is None
            and Tag.objects.filter(label__iexact=action.name).exists()
        ):
            errors.append(f'The tag name "{action.name}" is taken; pick another.')
        if action.type in GRAPH_IN_CHATS:
            errors.extend(_graph_errors(user, action.name))
        if action.type == Type.REPROCESS_FILES and not is_flag_enabled_for_user(
            user, ENABLE_RAG
        ):
            errors.append("Document sources are turned off for this user.")
        if action.agent is not None:
            errors.extend(draft_errors(action.agent, roster, user))
    return errors


def _graph_errors(user, name: str) -> List[str]:
    if not is_flag_enabled_for_user(user, ENABLE_RAG):
        return ["Knowledge graphs are turned off for this user."]
    if KnowledgeGraph.objects.filter(user=user, name__iexact=name).count() > 1:
        return [
            f'More than one knowledge graph is named "{name}". Ask the user to '
            "rename one on the Knowledge graphs page first."
        ]
    return []


def _stored(
    index, action: PlannedAction, user, file_names, chat_titles, roster
) -> Dict:
    find_new = _NEW_TARGET.get(action.type)
    return {
        "id": str(index),
        "type": action.type,
        "name": action.name,
        "is_new": action.type == Type.CREATE_AGENT
        or (bool(find_new) and find_new(user, action.name) is None),
        "description": action.description,
        "agent": stored_agent(action.agent, roster, user) if action.agent else None,
        "max_tokens": action.max_tokens,
        "can_undo": HANDLERS[action.type][1] is not None,
        "files": [{"id": i, "name": file_names[i]} for i in action.file_ids],
        "conversations": [
            {"id": i, "title": chat_titles[i]} for i in action.conversation_ids
        ],
        "status": ProposalActionStatus.PENDING,
        "notes": [],
        "journal": None,
    }


def _locked(user, proposal_id: int) -> AssistantProposal:
    proposal = (
        AssistantProposal.active_objects.select_for_update()
        .filter(user=user, pk=proposal_id)
        .first()
    )
    if proposal is None:
        raise ProposalNotFound()
    return proposal


def _selected(proposal, action_ids: Optional[Iterable[str]], status: str):
    wanted = None if action_ids is None else set(action_ids)
    return [
        action
        for action in proposal.plan["actions"]
        if action["status"] == status and (wanted is None or action["id"] in wanted)
    ]


def _save(proposal: AssistantProposal) -> AssistantProposal:
    statuses = {action["status"] for action in proposal.plan["actions"]}
    if statuses == {ProposalActionStatus.APPLIED}:
        proposal.status = ProposalStatus.APPLIED
    elif ProposalActionStatus.APPLIED in statuses:
        proposal.status = ProposalStatus.PARTIALLY_APPLIED
    else:
        proposal.status = ProposalStatus.PENDING
    proposal.decided_at = timezone.now()
    proposal.save(update_fields=["plan", "status", "decided_at", "updated_at"])
    return proposal


@transaction.atomic
def apply_actions(
    user,
    proposal_id: int,
    action_ids: Optional[List[str]] = None,
    model_choices: Optional[Dict[str, str]] = None,
) -> AssistantProposal:
    """Apply the chosen pending actions (all of them by default), in plan order.

    ``model_choices`` maps a create_agent action id to the offered model the
    user picked; an action without a choice gets its first option.
    """
    proposal = _locked(user, proposal_id)
    if proposal.status == ProposalStatus.DISCARDED:
        raise ProposalConflict("Restore this proposal before applying it.")
    for action in _selected(proposal, action_ids, ProposalActionStatus.PENDING):
        if action["type"] == Type.CREATE_AGENT:
            try:
                choose_model(action["agent"], (model_choices or {}).get(action["id"]))
            except ModelChoiceInvalid as exc:
                raise ProposalConflict(str(exc))
        apply, _ = HANDLERS[action["type"]]
        try:
            journal, notes = apply(user, action)
        except ApiRefused as refusal:
            action["notes"] = [str(refusal)]
            continue
        action.update(status=ProposalActionStatus.APPLIED, journal=journal, notes=notes)
    return _save(proposal)


@transaction.atomic
def undo_actions(
    user, proposal_id: int, action_ids: Optional[List[str]] = None
) -> AssistantProposal:
    """Revert the chosen applied actions (all by default), newest effect first."""
    proposal = _locked(user, proposal_id)
    for action in reversed(
        _selected(proposal, action_ids, ProposalActionStatus.APPLIED)
    ):
        if not action.get("can_undo", True):
            continue
        _, undo = HANDLERS[action["type"]]
        journal = action["journal"]
        try:
            notes = undo(user, journal) if journal else ["Nothing to undo."]
        except ApiRefused as refusal:
            action["notes"] = [str(refusal)]
            continue
        action.update(status=ProposalActionStatus.PENDING, journal=None, notes=notes)
        if action["type"] == Type.CREATE_AGENT:
            action["agent"]["selected_model_ref"] = None
    return _save(proposal)


@transaction.atomic
def discard_proposal(user, proposal_id: int) -> AssistantProposal:
    proposal = _locked(user, proposal_id)
    if proposal.status != ProposalStatus.PENDING:
        raise ProposalConflict("Undo the applied changes before discarding.")
    proposal.status = ProposalStatus.DISCARDED
    proposal.decided_at = timezone.now()
    proposal.save(update_fields=["status", "decided_at", "updated_at"])
    return proposal


@transaction.atomic
def restore_proposal(user, proposal_id: int) -> AssistantProposal:
    proposal = _locked(user, proposal_id)
    if proposal.status != ProposalStatus.DISCARDED:
        raise ProposalConflict("Only a discarded proposal can be restored.")
    return _save(proposal)
