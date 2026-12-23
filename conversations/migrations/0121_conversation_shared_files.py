import re
from collections import defaultdict
from itertools import chain
from typing import NamedTuple, Optional

from django.db import migrations, models
from django.db.models import Exists, F, OuterRef

SELECTIONS = (
    "selected_media_ids",
    "selected_embedding_ids",
    "selected_file_ids",
    "selected_library_ids",
    "selected_graph_ids",
)
FILE_SELECTIONS = SELECTIONS[:3]


class Pick(NamedTuple):
    """Another user's file selected in a chat."""

    chat_id: int
    user_id: int
    owner_id: Optional[int]
    file_id: int
    file_user_id: int


def _ids(saved):
    if not isinstance(saved, list):
        return []
    return [int(item) for item in saved if re.fullmatch("[1-9][0-9]{0,17}", str(item))]


def keep_only_ids_in_selections(apps, schema_editor):
    """The API saved any JSON here before it read and wrote these as id lists."""
    chats = apps.get_model("conversations", "Conversation")._base_manager
    for pk, *saved in chats.values_list("pk", *SELECTIONS).iterator():
        kept = [_ids(value) for value in saved]
        if kept != saved:
            chats.filter(pk=pk).update(**dict(zip(SELECTIONS, kept)))


def _picks_of_others_files(apps):
    # A bot's chats use its owner's files, so they are left alone.
    chats = apps.get_model("conversations", "Conversation")._base_manager.filter(
        user__isnull=False, bot_id__isnull=True
    )
    files = apps.get_model("files", "File")._base_manager
    file_users = dict(files.values_list("pk", "user_id"))
    rows = chats.values_list("pk", "user_id", "file_owner_id", *FILE_SELECTIONS)
    return [
        Pick(chat_id, user_id, owner_id, file_id, file_users[file_id])
        for chat_id, user_id, owner_id, *selections in rows.iterator()
        for file_id in set(chain(*selections))
        if file_users.get(file_id, user_id) != user_id
    ]


def _published_files(apps):
    chats = apps.get_model("conversations", "Conversation")._base_manager.filter(
        is_published=True, is_active=True, is_deleted=False
    )
    return {
        (user_id, file_id)
        for user_id, *selections in chats.values_list("user_id", *FILE_SELECTIONS)
        for file_id in chain(*selections)
    }


def record_files_of_existing_forks(apps, schema_editor):
    """Forks made before this field, and copies of them, keep what they came with.

    Messages copied at the fork have no cost, while messages sent in it have one,
    so the files on the former are the shared ones. A selection could be edited to
    hold any id, so a file that is only selected counts if its owner published it.
    A copy lost its file owner and all its messages lack a cost: it keeps only what
    its user's fork also has.
    """
    Conversation = apps.get_model("conversations", "Conversation")
    Shared = Conversation.shared_files.through
    Attachment = apps.get_model("conversations", "Message").files.through
    attached = Attachment._base_manager.filter(
        message__conversation__user__isnull=False
    )
    copied = attached.filter(message__cost__isnull=True)
    picks = _picks_of_others_files(apps)
    published = _published_files(apps)

    def share(chat_files):
        Shared._base_manager.bulk_create(
            (
                Shared(conversation_id=chat_id, file_id=file_id)
                for chat_id, file_id in chat_files
            ),
            ignore_conflicts=True,
        )

    def chat_files(attachments):
        return attachments.values_list("message__conversation_id", "file_id").distinct()

    share(
        chat_files(
            copied.filter(file__user_id=F("message__conversation__file_owner_id"))
        )
    )
    share(
        (pick.chat_id, pick.file_id)
        for pick in picks
        if pick.file_user_id == pick.owner_id
        and (pick.file_user_id, pick.file_id) in published
    )

    in_users_fork = Shared._base_manager.filter(
        conversation__user_id=OuterRef("message__conversation__user_id"),
        file_id=OuterRef("file_id"),
    )
    on_copies = copied.filter(
        Exists(in_users_fork), message__conversation__file_owner_id__isnull=True
    )
    in_forks = set(Shared._base_manager.values_list("conversation__user_id", "file_id"))
    picked_on_copies = [
        pick
        for pick in picks
        if pick.owner_id is None and (pick.user_id, pick.file_id) in in_forks
    ]
    owners = {
        **dict(on_copies.values_list("message__conversation_id", "file__user_id")),
        **{pick.chat_id: pick.file_user_id for pick in picked_on_copies},
    }
    share(chat_files(on_copies))
    share((pick.chat_id, pick.file_id) for pick in picked_on_copies)
    for chat_id, owner_id in owners.items():
        Conversation._base_manager.filter(pk=chat_id).update(file_owner_id=owner_id)

    # Whatever is left of other people's was never shared with these chats.
    shared = Shared._base_manager.filter(
        conversation_id=OuterRef("message__conversation_id"),
        file_id=OuterRef("file_id"),
    )
    # A bot's chats use its owner's files, so they are left alone.
    attached.filter(message__conversation__bot_id__isnull=True).exclude(
        file__user_id=F("message__conversation__user_id")
    ).exclude(Exists(shared)).delete()

    kept = set(Shared._base_manager.values_list("conversation_id", "file_id"))
    unshared = defaultdict(set)
    for pick in picks:
        if (pick.chat_id, pick.file_id) not in kept:
            unshared[pick.chat_id].add(pick.file_id)
    for chat_id, file_ids in unshared.items():
        chat = Conversation._base_manager.filter(pk=chat_id)
        saved = chat.values(*FILE_SELECTIONS).get()
        chat.update(
            **{
                name: [pk for pk in selected if pk not in file_ids]
                for name, selected in saved.items()
            }
        )


class Migration(migrations.Migration):

    dependencies = [
        ("conversations", "0120_conversation_assessment"),
        ("files", "0032_file_status_stored"),
    ]

    operations = [
        migrations.AddField(
            model_name="conversation",
            name="shared_files",
            field=models.ManyToManyField(
                blank=True,
                help_text="The original owner's files a forked conversation came with, and the only ones of theirs it may read.",
                related_name="shared_with_conversations",
                to="files.file",
            ),
        ),
        migrations.RunPython(
            keep_only_ids_in_selections, migrations.RunPython.noop, elidable=True
        ),
        migrations.RunPython(
            record_files_of_existing_forks, migrations.RunPython.noop, elidable=True
        ),
    ]
