"""Folders and knowledge graphs picked for a chat, resolved to their files.

A chat stores the group, not its files, so documents added to a folder or a
graph later are used from the next message on. Groups resolve only for the user
who owns them.
"""

from dataclasses import dataclass
from typing import Any, Dict, Iterable, List, Optional, Tuple

from django.db import transaction
from django.db.models import Q

from conversations.constants import RagMode
from conversations.models import Conversation
from files.constants import FileStatus
from files.models import File, Folder
from knowledge_graph.models import KnowledgeGraph

# Message fields that attach the user's documents to a turn.
SOURCE_KEYS = (
    "file_ids",
    "embedding_ids",
    "tag_ids",
    "folder_ids",
    "read_folder_ids",
    "library_ids",
    "graph_ids",
)

_PICKED_SOURCES = (
    "selected_file_ids",
    "selected_embedding_ids",
    "selected_folder_ids",
    "selected_read_folder_ids",
)


@dataclass(frozen=True)
class SwitchedSources:
    """What one chat searches now and read in full before."""

    chat_pk: int
    file_ids: List[int]
    folder_ids: List[int]


def folder_file_ids(user, folder_ids: Iterable[int], **filters) -> List[int]:
    """The documents in the user's folders."""
    return _document_ids(
        user, Q(folders__id__in=folder_ids, folders__user=user), **filters
    )


def graph_file_ids(user, graph_ids: Iterable[int]) -> List[int]:
    """The searchable documents behind the user's knowledge graphs."""
    return _document_ids(
        user,
        Q(knowledge_graphs__id__in=graph_ids, knowledge_graphs__user=user),
        status=FileStatus.PROCESSED,
    )


def _document_ids(user, group: Q, **filters) -> List[int]:
    files = File.active_objects.filter(group, user=user, is_media=False, **filters)
    return list(files.order_by("id").values_list("id", flat=True).distinct())


def _merged(ids: Iterable[int], more: Iterable[int]) -> List[int]:
    return list(dict.fromkeys([*ids, *more]))


def _without(ids: Iterable[int], dropped: Iterable[int]) -> List[int]:
    dropped = set(dropped)
    return [pk for pk in ids if pk not in dropped]


def add_group_files(user, message_data: Dict[str, Any]) -> None:
    """Add the turn's read-in-full folders and its graphs to its file lists."""
    if message_data.get("read_folder_ids"):
        message_data["file_ids"] = _merged(
            message_data["file_ids"],
            folder_file_ids(user, message_data["read_folder_ids"]),
        )
    if message_data.get("graph_ids"):
        message_data["embedding_ids"] = _merged(
            message_data["embedding_ids"],
            graph_file_ids(user, message_data["graph_ids"]),
        )


def _group_file_ids(chat: Conversation) -> Tuple[List[int], List[int]]:
    """The files behind the chat's groups: those it reads in full, and searches."""
    read = folder_file_ids(chat.user, chat.selected_read_folder_ids)
    searched = [
        *folder_file_ids(
            chat.user, chat.selected_folder_ids, status=FileStatus.PROCESSED
        ),
        *graph_file_ids(chat.user, chat.selected_graph_ids),
    ]
    return read, searched


def share_group_files(chat: Conversation) -> None:
    """Share what the chat's groups hold now; files added later stay private."""
    read, searched = _group_file_ids(chat)
    chat.shared_files.set([*read, *searched])


def freeze_groups_into_fork(original: Conversation, fork: Conversation) -> None:
    """Give another user's fork the groups' shared files: the groups aren't theirs."""
    shared = set(original.shared_files.values_list("pk", flat=True))
    read, searched = (
        [pk for pk in file_ids if pk in shared]
        for file_ids in _group_file_ids(original)
    )
    fork.shared_files.add(*read, *searched)
    fork.selected_file_ids = _merged(original.selected_file_ids, read)
    fork.selected_embedding_ids = _merged(original.selected_embedding_ids, searched)
    fork.selected_folder_ids = []
    fork.selected_read_folder_ids = []
    fork.selected_graph_ids = []
    fork.save(
        update_fields=[
            "selected_file_ids",
            "selected_embedding_ids",
            "selected_folder_ids",
            "selected_read_folder_ids",
            "selected_graph_ids",
        ]
    )


def searchable_instead(chat: Conversation) -> SwitchedSources:
    """What this chat reads in full and could search. A file that is not indexed
    cannot be searched, so it stays, and so does a folder that holds one."""
    unindexed = File.active_objects.filter(user=chat.user, is_media=False).exclude(
        status=FileStatus.PROCESSED
    )
    indexed = set(
        _document_ids(
            chat.user, Q(id__in=chat.selected_file_ids), status=FileStatus.PROCESSED
        )
    )
    incomplete = set(
        unindexed.filter(folders__id__in=chat.selected_read_folder_ids).values_list(
            "folders__id", flat=True
        )
    )
    return SwitchedSources(
        chat_pk=chat.pk,
        file_ids=[pk for pk in chat.selected_file_ids if pk in indexed],
        folder_ids=_without(chat.selected_read_folder_ids, incomplete),
    )


def search_instead_of_reading(user, chat_pks: Iterable[int]) -> List[SwitchedSources]:
    """Search what these chats read in full; returns only the chats that changed."""
    chats = list(
        Conversation._base_manager.select_for_update(of=("self",))
        .filter(user=user, pk__in=chat_pks)
        .select_related("user")
    )
    switched = []
    for chat in chats:
        change = searchable_instead(chat)
        if not (change.file_ids or change.folder_ids):
            continue
        chat.selected_file_ids = _without(chat.selected_file_ids, change.file_ids)
        chat.selected_embedding_ids = _merged(
            chat.selected_embedding_ids, change.file_ids
        )
        chat.selected_read_folder_ids = _without(
            chat.selected_read_folder_ids, change.folder_ids
        )
        chat.selected_folder_ids = _merged(chat.selected_folder_ids, change.folder_ids)
        switched.append(change)
    Conversation._base_manager.bulk_update(chats, _PICKED_SOURCES)
    return switched


def read_in_full_again(user, switched: Iterable[SwitchedSources]) -> None:
    """Undo search_instead_of_reading; sources removed since stay removed."""
    changes = {change.chat_pk: change for change in switched}
    chats = list(
        Conversation._base_manager.select_for_update().filter(user=user, pk__in=changes)
    )
    for chat in chats:
        change = changes[chat.pk]
        files = [pk for pk in change.file_ids if pk in chat.selected_embedding_ids]
        folders = [pk for pk in change.folder_ids if pk in chat.selected_folder_ids]
        chat.selected_embedding_ids = _without(chat.selected_embedding_ids, files)
        chat.selected_file_ids = _merged(chat.selected_file_ids, files)
        chat.selected_folder_ids = _without(chat.selected_folder_ids, folders)
        chat.selected_read_folder_ids = _merged(chat.selected_read_folder_ids, folders)
    Conversation._base_manager.bulk_update(chats, _PICKED_SOURCES)


def add_graph_to_chats(
    user, graph_id: int, chat_pks: Iterable[int]
) -> List[Tuple[int, str]]:
    """Pick a graph in these chats and search them by graph, as the source
    picker does; returns the chats that did not have it, each with the search
    mode it had."""
    chats = list(
        Conversation._base_manager.select_for_update()
        .filter(user=user, pk__in=chat_pks)
        .exclude(selected_graph_ids__contains=[graph_id])
    )
    changed = [(chat.pk, chat.rag_mode) for chat in chats]
    for chat in chats:
        chat.selected_graph_ids.append(graph_id)
        chat.rag_mode = RagMode.GRAPH
    Conversation._base_manager.bulk_update(chats, ["selected_graph_ids", "rag_mode"])
    return changed


def remove_graph_from_chats(
    user, graph_id: int, chat_pks: Optional[Iterable[int]] = None
) -> List[Tuple[int, str]]:
    """Unpick a graph in these chats, or in every chat when none are named. A
    chat left without a graph stops searching by graph. Returns the chats that
    had it, each with the search mode it had. Deleted chats are included: they
    can be restored."""
    chats = Conversation._base_manager.select_for_update().filter(
        user=user, selected_graph_ids__contains=[graph_id]
    )
    if chat_pks is not None:
        chats = chats.filter(pk__in=chat_pks)
    chats = list(chats)
    changed = [(chat.pk, chat.rag_mode) for chat in chats]
    for chat in chats:
        chat.selected_graph_ids.remove(graph_id)
        if chat.rag_mode == RagMode.GRAPH and not chat.selected_graph_ids:
            chat.rag_mode = RagMode.ADVANCED
    Conversation._base_manager.bulk_update(chats, ["selected_graph_ids", "rag_mode"])
    return changed


def delete_graph(graph: KnowledgeGraph) -> None:
    """Delete a graph and unpick it from every chat."""
    with transaction.atomic():
        remove_graph_from_chats(graph.user, graph.pk)
        graph.delete()


def delete_folder(folder: Folder) -> None:
    """Delete a folder, keeping its files, and unpick it from every chat."""
    with transaction.atomic():
        for field in ("selected_folder_ids", "selected_read_folder_ids"):
            chats = Conversation.active_objects.filter(
                user_id=folder.user_id, **{f"{field}__contains": [folder.pk]}
            )
            for chat in chats:
                getattr(chat, field).remove(folder.pk)
            Conversation.active_objects.bulk_update(chats, [field])
        folder.delete()
