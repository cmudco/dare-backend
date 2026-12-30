"""Applying and undoing each kind of proposed change.

Every ``apply`` returns a journal of exactly what it changed (skipping what
was already in place) plus notes for the user; ``undo`` reverts only what its
journal recorded, so applying and undoing can go back and forth safely. An
action stored with ``can_undo`` false is applied for good.
Deletes are soft: the rows stay and undo restores them.
"""

from dataclasses import asdict
from typing import Any, Callable, Dict, List, Optional, Tuple

from django.db.models import Q, QuerySet

from assistant.constants import ProposalActionType as Type
from assistant.domain.change_plan import FOLDER, GRAPH, PROJECT, SHAPES, TAG
from assistant.models import AssistantThread
from assistant.services.agent_builder import create_agent, remove_agent
from conversations.constants import ConversationSource, RagMode
from conversations.models import Conversation
from conversations.services.reply_news import chat_moves_on
from conversations.services.source_groups import (
    SwitchedSources,
    add_graph_to_chats,
    delete_folder,
    read_in_full_again,
    remove_graph_from_chats,
    search_instead_of_reading,
)
from files.constants import DocumentReprocessingAction
from files.models import File, Folder, Tag
from files.services.document_reprocessing_service import (
    DocumentReprocessingCommand,
    DocumentReprocessingService,
    ReprocessingUnavailable,
)
from files.services.trash_service import move_to_trash, restore_files
from knowledge_graph.models import KnowledgeGraph
from mcp.services import dare_actions
from mcp.services.dare_api import ApiRefused
from notifications.services import announce
from projects.constants import PROJECT_DESCRIPTION_MAX_LENGTH
from projects.models import PersonalProject
from projects.services.project_service import touch_project

Action = Dict[str, Any]
Journal = Dict[str, Any]
Notes = List[str]


def live_files(user, ids):
    return File.active_objects.filter(user=user, is_media=False, id__in=ids)


def live_chats(user, conversation_ids):
    return Conversation.active_objects.filter(
        user=user,
        source=ConversationSource.DARE,
        conversation_id__in=conversation_ids,
    )


# What each noun names: the rows it can be, and the field that holds the name.
_NAMED: Dict[str, Callable[[Any], Tuple[QuerySet, str]]] = {
    FOLDER: lambda user: (Folder.objects.filter(user=user), "name"),
    TAG: lambda user: (Tag.objects.filter(Q(user=user) | Q(user=None)), "label"),
    PROJECT: lambda user: (PersonalProject.active_objects.filter(user=user), "name"),
    GRAPH: lambda user: (KnowledgeGraph.objects.filter(user=user), "name"),
}


def named(user, noun: str, name: str) -> List[Any]:
    """The user's things of that name; one spelled exactly so beats the others."""
    if noun not in _NAMED:
        return []
    rows, field = _NAMED[noun](user)
    found = list(rows.filter(**{f"{field}__iexact": name}))
    return [row for row in found if getattr(row, field) == name] or found


def _target(user, action: Action) -> Any:
    """The very thing the card was made for, or whatever has the name by now when
    there was none yet; None when there still is none. Raises ApiRefused when the
    thing is gone."""
    shape, target_id = SHAPES[action["type"]], action.get("target_id")
    if target_id is None:
        found = next(iter(named(user, shape.noun, action["name"])), None)
    else:
        rows, _ = _NAMED[shape.noun](user)
        found = rows.filter(pk=target_id).first()
    if found is None and (target_id or shape.exists):
        raise ApiRefused(f"The {shape.noun} no longer exists.")
    return found


def _file_ids(action: Action) -> List[int]:
    return [file["id"] for file in action["files"]]


def _chat_ids(action: Action) -> List[str]:
    return [chat["id"] for chat in action["conversations"]]


def _plural(count: int, noun: str) -> str:
    return f"{count} {noun}{'' if count == 1 else 's'}"


def _gone_notes(action: Action, found_files: int, found_chats: int = 0) -> Notes:
    notes = []
    missing_files = len(action["files"]) - found_files
    missing_chats = len(action["conversations"]) - found_chats
    if missing_files:
        notes.append(f"{_plural(missing_files, 'file')} no longer exist.")
    if missing_chats:
        notes.append(f"{_plural(missing_chats, 'chat')} no longer exist.")
    return notes


def _has_content(project: PersonalProject) -> bool:
    return (
        Conversation.active_objects.filter(project=project).exists()
        or project.files.exists()
        or project.folders.exists()
        or project.libraries.exists()
        or project.workflows.exists()
    )


# --- Folders -----------------------------------------------------------------


def _apply_add_to_folder(user, action: Action) -> Tuple[Journal, Notes]:
    folder, created = _target(user, action), False
    if folder is None:
        folder, created = Folder.objects.get_or_create(user=user, name=action["name"])
    ids = set(live_files(user, _file_ids(action)).values_list("id", flat=True))
    already = set(folder.files.filter(id__in=ids).values_list("id", flat=True))
    added = sorted(ids - already)
    folder.files.add(*added)
    notes = _gone_notes(action, len(ids))
    if already:
        notes.append(f"{_plural(len(already), 'file')} already in this folder.")
    return {"folder_id": folder.id, "created": created, "added": added}, notes


def _undo_add_to_folder(user, journal: Journal) -> Notes:
    folder = Folder.objects.filter(user=user, pk=journal["folder_id"]).first()
    if folder is None:
        return ["The folder no longer exists."]
    folder.files.remove(*journal["added"])
    if (
        journal["created"]
        and not folder.files.exists()
        and not folder.personal_projects.exists()
    ):
        delete_folder(folder)
    return []


def _apply_remove_from_folder(user, action: Action) -> Tuple[Journal, Notes]:
    folder = _target(user, action)
    removed = sorted(
        folder.files.filter(id__in=_file_ids(action)).values_list("id", flat=True)
    )
    folder.files.remove(*removed)
    notes = []
    if len(removed) < len(action["files"]):
        notes.append(
            f"{_plural(len(action['files']) - len(removed), 'file')} "
            "were not in this folder."
        )
    return {"folder_id": folder.id, "removed": removed}, notes


def _undo_remove_from_folder(user, journal: Journal) -> Notes:
    folder = Folder.objects.filter(user=user, pk=journal["folder_id"]).first()
    if folder is None:
        return ["The folder no longer exists."]
    folder.files.add(*File._base_manager.filter(user=user, id__in=journal["removed"]))
    return []


# --- Tags --------------------------------------------------------------------


def _apply_add_tag(user, action: Action) -> Tuple[Journal, Notes]:
    tag = _target(user, action)
    created = tag is None
    if created:
        # Tag labels are unique across all accounts.
        if Tag.objects.filter(label__iexact=action["name"]).exists():
            return {}, [f'The tag name "{action["name"]}" is unavailable.']
        tag = Tag.objects.create(user=user, label=action["name"])
    ids = set(live_files(user, _file_ids(action)).values_list("id", flat=True))
    already = set(tag.files.filter(id__in=ids).values_list("id", flat=True))
    added = sorted(ids - already)
    tag.files.add(*added)
    notes = _gone_notes(action, len(ids))
    if already:
        notes.append(f"{_plural(len(already), 'file')} already had this tag.")
    return {"tag_id": tag.id, "created": created, "added": added}, notes


def _undo_add_tag(user, journal: Journal) -> Notes:
    tag = Tag.objects.filter(Q(user=user) | Q(user=None), pk=journal["tag_id"]).first()
    if tag is None:
        return ["The tag no longer exists."]
    tag.files.remove(*journal["added"])
    if journal["created"] and tag.user_id == user.id and not tag.files.exists():
        tag.delete()
    return []


def _apply_remove_tag(user, action: Action) -> Tuple[Journal, Notes]:
    tag = _target(user, action)
    removed = sorted(
        tag.files.filter(user=user, id__in=_file_ids(action)).values_list(
            "id", flat=True
        )
    )
    tag.files.remove(*removed)
    notes = []
    if len(removed) < len(action["files"]):
        notes.append(
            f"{_plural(len(action['files']) - len(removed), 'file')} "
            "did not have this tag."
        )
    return {"tag_id": tag.id, "removed": removed}, notes


def _undo_remove_tag(user, journal: Journal) -> Notes:
    tag = Tag.objects.filter(Q(user=user) | Q(user=None), pk=journal["tag_id"]).first()
    if tag is None:
        return ["The tag no longer exists."]
    tag.files.add(*File._base_manager.filter(user=user, id__in=journal["removed"]))
    return []


# --- Files and chats ---------------------------------------------------------


def _apply_delete_files(user, action: Action) -> Tuple[Journal, Notes]:
    deleted = sorted(live_files(user, _file_ids(action)).values_list("id", flat=True))
    move_to_trash(user, deleted)
    return {"deleted": deleted}, _gone_notes(action, len(deleted))


def _undo_delete_files(user, journal: Journal) -> Notes:
    # Files purged from Recently deleted since are gone for good.
    remaining = File._base_manager.filter(user=user, id__in=journal["deleted"])
    purged = len(journal["deleted"]) - remaining.count()
    restore_files(user, journal["deleted"])
    if purged:
        return [f"{_plural(purged, 'file')} already deleted permanently."]
    return []


def _apply_delete_conversations(user, action: Action) -> Tuple[Journal, Notes]:
    chats = live_chats(user, _chat_ids(action))
    deleted = sorted(chats.values_list("id", flat=True))
    Conversation._base_manager.filter(user=user, id__in=deleted).update(is_deleted=True)
    announce(chat_moves_on, user.pk, *deleted)
    return {"deleted": deleted}, _gone_notes(action, 0, len(deleted))


def _undo_delete_conversations(user, journal: Journal) -> Notes:
    Conversation._base_manager.filter(user=user, id__in=journal["deleted"]).update(
        is_deleted=False
    )
    return []


# --- Knowledge graphs in chats -------------------------------------------------


def _change_graph_in_chats(
    change: Callable[[Any, int, List[int]], List[Tuple[int, str]]],
    unchanged_note: str,
) -> Callable[[Any, Action], Tuple[Journal, Notes]]:
    """An apply that adds or removes the named graph and journals the chats."""

    def apply(user, action: Action) -> Tuple[Journal, Notes]:
        graph = _target(user, action)
        chats = list(live_chats(user, _chat_ids(action)).values_list("pk", flat=True))
        changed = change(user, graph.id, chats)
        notes = _gone_notes(action, 0, len(chats))
        if len(changed) < len(chats):
            unchanged = _plural(len(chats) - len(changed), "chat")
            notes.append(f"{unchanged} {unchanged_note}")
        return {"graph_id": graph.id, "chats": changed}, notes

    return apply


def _undo_add_graph_to_chats(user, journal: Journal) -> Notes:
    before = dict(journal["chats"])
    for pk, mode in remove_graph_from_chats(user, journal["graph_id"], before):
        # A search mode the user has picked since stays.
        if mode == RagMode.GRAPH:
            _set_search_mode(user, pk, before[pk])
    return []


def _undo_remove_graph_from_chats(user, journal: Journal) -> Notes:
    if not KnowledgeGraph.objects.filter(user=user, pk=journal["graph_id"]).exists():
        return ["The knowledge graph no longer exists."]
    before = dict(journal["chats"])
    for pk, _ in add_graph_to_chats(user, journal["graph_id"], before):
        _set_search_mode(user, pk, before[pk])
    return []


def _set_search_mode(user, chat_pk: int, mode: str) -> None:
    Conversation._base_manager.filter(user=user, pk=chat_pk).update(rag_mode=mode)


# --- Sources in chats ----------------------------------------------------------


def _apply_search_files_in_chats(user, action: Action) -> Tuple[Journal, Notes]:
    chats = list(live_chats(user, _chat_ids(action)).values_list("pk", flat=True))
    switched = search_instead_of_reading(user, chats)
    notes = _gone_notes(action, 0, len(chats))
    if len(switched) < len(chats):
        unchanged = _plural(len(chats) - len(switched), "chat")
        notes.append(f"{unchanged} had nothing that could be searched instead.")
    return {"switched": [asdict(change) for change in switched]}, notes


def _undo_search_files_in_chats(user, journal: Journal) -> Notes:
    read_in_full_again(
        user, [SwitchedSources(**change) for change in journal["switched"]]
    )
    return []


# --- Fixes --------------------------------------------------------------------


def _apply_reprocess_files(user, action: Action) -> Tuple[Journal, Notes]:
    files = list(live_files(user, _file_ids(action)))
    notes = _gone_notes(action, len(files))
    started = []
    for file in files:
        command = DocumentReprocessingCommand(
            file.pk,
            user.pk,
            action=DocumentReprocessingAction.REPARSE,
            processing_mode=file.processing_mode,
        )
        try:
            DocumentReprocessingService().start(command)
        except ReprocessingUnavailable as error:
            notes.append(f"{file.name}: {error}")
        else:
            started.append(file.pk)
    return {"started": started}, notes


# --- Agents ------------------------------------------------------------------


def _apply_create_agent(user, action: Action) -> Tuple[Journal, Notes]:
    return create_agent(user, action["name"], action["description"], action["agent"])


def _undo_create_agent(user, journal: Journal) -> Notes:
    return remove_agent(user, journal)


# --- Projects ----------------------------------------------------------------


def _apply_create_project(user, action: Action) -> Tuple[Journal, Notes]:
    if named(user, PROJECT, action["name"]):
        return {}, ["A project with this name already exists."]
    project = PersonalProject.active_objects.create(
        user=user,
        name=action["name"],
        description=action["description"][:PROJECT_DESCRIPTION_MAX_LENGTH],
    )
    return {"project_id": project.id}, []


def _undo_create_project(user, journal: Journal) -> Notes:
    project = PersonalProject.active_objects.filter(
        user=user, pk=journal["project_id"]
    ).first()
    if project is None:
        return []
    if _has_content(project):
        return ["The project was kept because it now has chats or sources."]
    project.soft_delete()
    return []


def _apply_add_to_project(user, action: Action) -> Tuple[Journal, Notes]:
    project = _target(user, action)
    created = project is None
    if created:
        project = PersonalProject.active_objects.create(user=user, name=action["name"])
    file_ids = set(live_files(user, _file_ids(action)).values_list("id", flat=True))
    already = set(project.files.filter(id__in=file_ids).values_list("id", flat=True))
    files_added = sorted(file_ids - already)
    project.files.add(*files_added)
    chats = list(live_chats(user, _chat_ids(action)))
    moved = [
        [chat.id, chat.project_id] for chat in chats if chat.project_id != project.id
    ]
    Conversation._base_manager.filter(user=user, id__in=[pk for pk, _ in moved]).update(
        project=project
    )
    touch_project(project)
    notes = _gone_notes(action, len(file_ids), len(chats))
    if len(moved) < len(chats):
        notes.append(
            f"{_plural(len(chats) - len(moved), 'chat')} already in this project."
        )
    return {
        "project_id": project.id,
        "created": created,
        "files_added": files_added,
        "chats_moved": moved,
    }, notes


def _undo_add_to_project(user, journal: Journal) -> Notes:
    project = PersonalProject.active_objects.filter(
        user=user, pk=journal["project_id"]
    ).first()
    if project is None:
        return ["The project no longer exists."]
    project.files.remove(*journal["files_added"])
    live_projects = set(
        PersonalProject.active_objects.filter(
            user=user, pk__in=[previous for _, previous in journal["chats_moved"]]
        ).values_list("id", flat=True)
    )
    for chat_pk, previous in journal["chats_moved"]:
        Conversation._base_manager.filter(
            user=user, pk=chat_pk, project_id=project.id
        ).update(project_id=previous if previous in live_projects else None)
    if journal["created"] and not _has_content(project):
        project.soft_delete()
    return []


def _apply_remove_from_project(user, action: Action) -> Tuple[Journal, Notes]:
    project = _target(user, action)
    files_removed = sorted(
        project.files.filter(id__in=_file_ids(action)).values_list("id", flat=True)
    )
    project.files.remove(*files_removed)
    chats_removed = sorted(
        live_chats(user, _chat_ids(action))
        .filter(project=project)
        .values_list("id", flat=True)
    )
    Conversation._base_manager.filter(user=user, id__in=chats_removed).update(
        project=None
    )
    notes = []
    skipped = (
        len(action["files"])
        + len(action["conversations"])
        - len(files_removed)
        - len(chats_removed)
    )
    if skipped:
        notes.append(f"{_plural(skipped, 'item')} were not in this project.")
    return {
        "project_id": project.id,
        "files_removed": files_removed,
        "chats_removed": chats_removed,
    }, notes


def _undo_remove_from_project(user, journal: Journal) -> Notes:
    project = PersonalProject.active_objects.filter(
        user=user, pk=journal["project_id"]
    ).first()
    if project is None:
        return ["The project no longer exists."]
    project.files.add(
        *File._base_manager.filter(user=user, id__in=journal["files_removed"])
    )
    Conversation._base_manager.filter(
        user=user, pk__in=journal["chats_removed"], project=None
    ).update(project=project)
    return []


def _apply_delete_project(user, action: Action) -> Tuple[Journal, Notes]:
    project = _target(user, action)
    released = sorted(
        Conversation.active_objects.filter(project=project).values_list("id", flat=True)
    )
    Conversation._base_manager.filter(user=user, id__in=released).update(project=None)
    # Its channel goes on as a chat: the card with the Undo may be in there.
    channels = AssistantThread.active_objects.filter(user=user, project=project)
    channel = channels.values_list("pk", flat=True).first()
    channels.update(project=None)
    project.soft_delete()
    notes = []
    if released:
        notes.append(f"{_plural(len(released), 'chat')} moved back to your chat list.")
    journal = {
        "project_id": project.id,
        "chats_released": released,
        "channel_id": channel,
    }
    return journal, notes


def _undo_delete_project(user, journal: Journal) -> Notes:
    project = PersonalProject.objects.filter(
        user=user, pk=journal["project_id"]
    ).first()
    if project is None:
        return ["The project no longer exists."]
    project.undelete()
    Conversation._base_manager.filter(
        user=user, pk__in=journal["chats_released"], project=None
    ).update(project=project)
    AssistantThread.active_objects.filter(
        user=user, pk=journal.get("channel_id"), project=None
    ).update(project=project)
    return []


# --- Actions of the DARE MCP -------------------------------------------------


def _apply_run_action(user, action: Action) -> Tuple[Journal, Notes]:
    ran = action["run"]
    if ran["price_usd"] is not None:
        price = dare_actions.price_now(user, ran["action"], ran["inputs"])
        agreed, ran["price_usd"] = ran["price_usd"], price
        if price > agreed:
            raise ApiRefused("The price went up. Press again if that is all right.")
    outcome = dare_actions.run(user, ran["action"], ran["inputs"])
    ran.update(page=outcome.page, result=outcome.result)
    journal = {
        "action": ran["action"],
        "inputs": ran["inputs"],
        "before": outcome.before,
        "after": outcome.after,
    }
    return journal, outcome.notes


def _undo_run_action(user, journal: Journal) -> Notes:
    dare_actions.undo(
        user,
        journal["action"],
        journal["inputs"],
        journal["before"],
        journal["after"],
    )
    return []


HANDLERS: Dict[
    str,
    Tuple[
        Callable[[Any, Action], Tuple[Journal, Notes]],
        Optional[Callable[[Any, Journal], Notes]],
    ],
] = {
    Type.ADD_TO_FOLDER: (_apply_add_to_folder, _undo_add_to_folder),
    Type.REMOVE_FROM_FOLDER: (_apply_remove_from_folder, _undo_remove_from_folder),
    Type.ADD_TAG: (_apply_add_tag, _undo_add_tag),
    Type.REMOVE_TAG: (_apply_remove_tag, _undo_remove_tag),
    Type.DELETE_FILES: (_apply_delete_files, _undo_delete_files),
    Type.CREATE_PROJECT: (_apply_create_project, _undo_create_project),
    Type.ADD_TO_PROJECT: (_apply_add_to_project, _undo_add_to_project),
    Type.REMOVE_FROM_PROJECT: (_apply_remove_from_project, _undo_remove_from_project),
    Type.DELETE_PROJECT: (_apply_delete_project, _undo_delete_project),
    Type.DELETE_CONVERSATIONS: (
        _apply_delete_conversations,
        _undo_delete_conversations,
    ),
    Type.ADD_GRAPH_TO_CHATS: (
        _change_graph_in_chats(add_graph_to_chats, "already used this graph."),
        _undo_add_graph_to_chats,
    ),
    Type.REMOVE_GRAPH_FROM_CHATS: (
        _change_graph_in_chats(remove_graph_from_chats, "did not use this graph."),
        _undo_remove_graph_from_chats,
    ),
    Type.SEARCH_FILES_IN_CHATS: (
        _apply_search_files_in_chats,
        _undo_search_files_in_chats,
    ),
    Type.CREATE_AGENT: (_apply_create_agent, _undo_create_agent),
    Type.REPROCESS_FILES: (_apply_reprocess_files, None),
    Type.RUN_ACTION: (_apply_run_action, _undo_run_action),
}
