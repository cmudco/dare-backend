import re

from django.db import migrations, models
from django.db.models import Exists, F, OuterRef

SELECTIONS = (
    "selected_media_ids",
    "selected_embedding_ids",
    "selected_file_ids",
    "selected_library_ids",
    "selected_graph_ids",
)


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


def record_files_of_existing_forks(apps, schema_editor):
    """Forks made before this field, and copies of them, keep what they came with.

    Messages copied at the fork have no cost, while messages sent in it have one,
    so the files on the former are the shared ones. A copy lost its file owner and
    all its messages lack a cost: it keeps only what its user's fork also has.
    """
    Conversation = apps.get_model("conversations", "Conversation")
    Shared = Conversation.shared_files.through
    Attachment = apps.get_model("conversations", "Message").files.through
    attached = Attachment._base_manager.filter(
        message__conversation__user__isnull=False
    )
    copied = attached.filter(message__cost__isnull=True)

    def share(attachments):
        rows = attachments.values_list("message__conversation_id", "file_id")
        Shared._base_manager.bulk_create(
            Shared(conversation_id=chat_id, file_id=file_id)
            for chat_id, file_id in rows.distinct()
        )

    share(copied.filter(file__user_id=F("message__conversation__file_owner_id")))

    in_users_fork = Shared._base_manager.filter(
        conversation__user_id=OuterRef("message__conversation__user_id"),
        file_id=OuterRef("file_id"),
    )
    on_copies = copied.filter(
        Exists(in_users_fork), message__conversation__file_owner_id__isnull=True
    )
    owners = dict(on_copies.values_list("message__conversation_id", "file__user_id"))
    share(on_copies)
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
