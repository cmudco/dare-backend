"""Change proposals: recorded by the assistant, applied and undone by the user.

The assistant can only *propose*. Applying, undoing, discarding and restoring
are separate user requests; each action can go back and forth any number of
times because undo reverts exactly what the last apply journaled.
"""

from dataclasses import asdict
from typing import Any, Dict, Iterable, List, Optional

from django.db import transaction
from django.utils import timezone
from django.utils.translation import gettext as _

from assistant.constants import SUMMARY_MAX_LENGTH, ProposalActionStatus
from assistant.constants import ProposalActionType as Type
from assistant.constants import ProposalStatus
from assistant.domain.change_plan import (
    GRAPH,
    PROJECT,
    TAG,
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
from assistant.services.proposal_actions import HANDLERS, live_chats, live_files, named
from feature_flags.constants import ENABLE_RAG
from feature_flags.services import is_flag_enabled_for_user
from files.models import Tag
from mcp.services.dare_actions import ActionInvalid, Prepared, prepare, run
from mcp.services.dare_api import ApiRefused
from sharing.services.sharing_service import SharingService


class ProposalNotFound(Exception):
    pass


class ProposalConflict(Exception):
    """The request does not fit the proposal's current state."""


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
    # What each change is about, by its name.
    found = [named(user, action.shape.noun, action.name) for action in plan.actions]
    errors = _reference_errors(
        user, plan.actions, found, file_names, chat_titles, roster
    )
    if errors:
        return {"success": False, "error": " ".join(errors)}
    actions = [
        _planned_as_stored(
            str(index),
            action,
            next(iter(targets), None),
            user,
            file_names,
            chat_titles,
            roster,
        )
        for index, (action, targets) in enumerate(zip(plan.actions, found), start=1)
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
    }


def run_action(user, arguments: Dict[str, Any]) -> Dict[str, Any]:
    """Run an action of the DARE MCP: one that reads answers at once, any other
    becomes a card that waits for the user."""
    try:
        prepared = prepare(user, arguments["name"], arguments.get("inputs", {}))
        if prepared.action.reads:
            answer = run(user, prepared.action.name, prepared.arguments).result
            return {"success": True, "answer": answer}
    except (ActionInvalid, ApiRefused) as problem:
        return {"success": False, "error": str(problem)}
    proposal = AssistantProposal.active_objects.create(
        user=user,
        summary=prepared.title[:SUMMARY_MAX_LENGTH],
        plan={"actions": [_run_as_stored(prepared)]},
    )
    return {
        "success": True,
        "proposal_id": proposal.id,
        "card": prepared.title,
        "waits_for_button": prepared.action.button,
        "price_usd": prepared.price_usd,
    }


def _run_as_stored(prepared: Prepared) -> Dict[str, Any]:
    action = prepared.action
    return _stored(
        "1",
        Type.RUN_ACTION,
        name=prepared.title,
        notice=action.notice,
        can_undo=prepared.can_undo,
        run={
            "action": action.name,
            "inputs": prepared.arguments,
            "area": action.area,
            "effect": prepared.effect.value,
            "button": action.button,
            "details": [asdict(detail) for detail in prepared.details],
            "price_usd": prepared.price_usd,
            "seen_by_others": prepared.seen_by_others,
            "question": prepared.arguments.get("question", ""),
            "goes_there": action.goes_there,
            "page": "",
            "result": None,
        },
    )


def _stored(action_id: str, kind: str, **known) -> Dict[str, Any]:
    """One change of a proposal, as its card shows it and applying it reads it."""
    return {
        "id": action_id,
        "type": kind,
        "name": "",
        # What the name stood for when the card was made; None for something new.
        "target_id": None,
        "is_new": False,
        "description": "",
        "notice": "",
        "agent": None,
        "run": None,
        "can_undo": True,
        "files": [],
        "conversations": [],
        "status": ProposalActionStatus.PENDING,
        "notes": [],
        "journal": None,
        **known,
    }


def _reference_errors(
    user, actions, found, file_names, chat_titles, roster
) -> List[str]:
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
    for action, targets in zip(actions, found):
        errors.extend(_name_errors(action, targets))
        needs_documents = (
            action.shape.noun == GRAPH or action.type == Type.REPROCESS_FILES
        )
        if needs_documents and not is_flag_enabled_for_user(user, ENABLE_RAG):
            errors.append(
                "Documents and knowledge graphs are turned off for this user."
            )
        if action.agent is not None:
            errors.extend(draft_errors(action.agent, roster, user))
    return errors


def _name_errors(action: PlannedAction, found: List[Any]) -> List[str]:
    """Why the name does not say which thing is meant, or cannot be used."""
    noun, name, exists = action.shape.noun, action.name, action.shape.exists
    if len(found) > 1:
        return [
            f'More than one {noun} is named "{name}". Ask the user to rename one first.'
        ]
    if exists and not found:
        return [f'There is no {noun} named "{name}".']
    if exists is False and found:
        return [f'A {noun} named "{name}" already exists; use add_to_{noun} instead.']
    taken = Tag.objects.filter(label__iexact=name)
    if noun == TAG and not found and taken.exists():
        return [f'The tag name "{name}" is taken; pick another.']
    return []


def _planned_as_stored(
    action_id: str,
    action: PlannedAction,
    target: Any,
    user,
    file_names,
    chat_titles,
    roster,
) -> Dict[str, Any]:
    return _stored(
        action_id,
        action.type,
        name=action.name,
        target_id=target and target.pk,
        is_new=bool(action.shape.noun) and target is None,
        description=action.description,
        notice=_notice(user, action, target),
        agent=stored_agent(action.agent, roster, user) if action.agent else None,
        can_undo=HANDLERS[action.type][1] is not None,
        files=[{"id": i, "name": file_names[i]} for i in action.file_ids],
        conversations=[
            {"id": i, "title": chat_titles[i]} for i in action.conversation_ids
        ],
    )


def _notice(user, action: PlannedAction, target) -> str:
    """What the change leads to that its name does not say."""
    if action.type == Type.REPROCESS_FILES:
        return _("Describing the pictures in them again can cost money.")
    adds_to_project = action.type == Type.ADD_TO_PROJECT and action.file_ids and target
    if adds_to_project and (
        target.is_published
        or SharingService.get_recipients("project", str(target.pk), user).exists()
    ):
        return _("Other people can copy this project, and these files with it.")
    return ""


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
    price_usd: Optional[float] = None,
) -> AssistantProposal:
    """Apply the chosen pending actions (all of them by default), in plan order.

    ``model_choices`` maps a create_agent action id to the offered model the
    user picked; an action without a choice gets its first option. ``price_usd`` is
    the price their card showed: another tab may have been told a later one.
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
        if price_usd is not None and action.get("run"):
            action["run"]["price_usd"] = price_usd
        apply = HANDLERS[action["type"]][0]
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
        undo = HANDLERS[action["type"]][1]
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
