from django.db import migrations, models
from django.db.models import Q


def record_files_of_existing_forks(apps, schema_editor):
    """A fork made before this field keeps the owner's files it already uses."""
    Conversation = apps.get_model("conversations", "Conversation")
    Message = apps.get_model("conversations", "Message")
    File = apps.get_model("files", "File")
    forks = Conversation._base_manager.filter(file_owner_id__isnull=False)
    for fork in forks.iterator():
        selected = [
            *(fork.selected_file_ids or ()),
            *(fork.selected_embedding_ids or ()),
            *(fork.selected_media_ids or ()),
        ]
        attached = Message._base_manager.filter(
            conversation=fork, files__isnull=False
        ).values("files")
        fork.shared_files.set(
            File._base_manager.filter(
                Q(pk__in=selected) | Q(pk__in=attached), user_id=fork.file_owner_id
            ).values_list("pk", flat=True)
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
            record_files_of_existing_forks, migrations.RunPython.noop, elidable=True
        ),
    ]
