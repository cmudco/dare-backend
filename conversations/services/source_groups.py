"""Folders and knowledge graphs picked for a chat, resolved to their files.

A chat stores the group, not its files, so documents added to a folder or a
graph later are used from the next message on. Groups resolve only for the user
who owns them.
"""

from typing import Any, Dict, Iterable, List, Optional, Tuple

from django.db.models import Q

from conversations.constants import RagMode
from conversations.models import Conversation
from files.constants import FileStatus
from files.models import File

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


def folder_file_ids(user, folder_ids: Iterable[int]) -> List[int]:
    """Every document in the user's folders, for reading in full."""
    return _document_ids(user, Q(folders__id__in=folder_ids, folders__user=user))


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


def freeze_groups_into_fork(original: Conversation, fork: Conversation) -> None:
    """Give another user's fork the files as they stand: its groups aren't theirs."""
    owner = original.user
    fork.selected_file_ids = _merged(
        original.selected_file_ids,
        folder_file_ids(owner, original.selected_read_folder_ids),
    )
    fork.selected_embedding_ids = _merged(
        original.selected_embedding_ids,
        [
            *folder_file_ids(owner, original.selected_folder_ids),
            *graph_file_ids(owner, original.selected_graph_ids),
        ],
    )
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
