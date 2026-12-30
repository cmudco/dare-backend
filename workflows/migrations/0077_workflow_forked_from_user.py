import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


def mark_existing_copies(apps, schema_editor):
    """Copies were told apart by their parent chain: its first other owner made them."""
    Workflow = apps.get_model("workflows", "Workflow")
    rows = {
        pk: (parent_id, user_id)
        for pk, parent_id, user_id in Workflow._base_manager.values_list(
            "pk", "parent_id", "user_id"
        )
    }
    for pk, (parent_id, user_id) in rows.items():
        # `parent` was editable over REST, so a chain may loop.
        seen = {pk}
        while parent_id in rows and parent_id not in seen:
            seen.add(parent_id)
            parent_id, parent_owner_id = rows[parent_id]
            if parent_owner_id != user_id:
                Workflow._base_manager.filter(pk=pk).update(
                    forked_from_user_id=parent_owner_id
                )
                break


class Migration(migrations.Migration):

    dependencies = [
        ("workflows", "0076_remove_foreign_node_files"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.AddField(
            model_name="workflow",
            name="forked_from_user",
            field=models.ForeignKey(
                blank=True,
                help_text="Original owner when this workflow was cloned from another user.",
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name="shared_workflow_copies",
                to=settings.AUTH_USER_MODEL,
            ),
        ),
        migrations.RunPython(
            mark_existing_copies, migrations.RunPython.noop, elidable=True
        ),
    ]
