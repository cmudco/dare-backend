"""Folders and knowledge graphs picked for a chat, resolved to their files.

A chat stores the group, not its files, so documents added to a folder or a
graph later are used from the next message on. Groups resolve only for the user
who owns them.
"""

from typing import Any, Dict, Iterable, List, Tuple

from django.db import transaction
from django.db.models import Q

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


def delete_folder(folder: Folder) -> None:
    """Delete a folder, keeping its files, and unpick it from every chat."""
    with transaction.atomic():
        _unpick_from_chats(folder, "selected_folder_ids", "selected_read_folder_ids")
        folder.delete()


def delete_graph(graph: KnowledgeGraph) -> None:
    """Delete a graph and unpick it from every chat."""
    with transaction.atomic():
        _unpick_from_chats(graph, "selected_graph_ids")
        graph.delete()


def _unpick_from_chats(group, *fields: str) -> None:
    for field in fields:
        chats = Conversation.active_objects.filter(
            user_id=group.user_id, **{f"{field}__contains": [group.pk]}
        )
        for chat in chats:
            getattr(chat, field).remove(group.pk)
        Conversation.active_objects.bulk_update(chats, [field])
