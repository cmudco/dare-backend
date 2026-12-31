from django.db import migrations
from django.db.models import F, OuterRef, Subquery

NODE_FILES = (
    ("stepnodedata", "StepNodeData", ("content_files", "embedding_files")),
    ("filenodedata", "FileNodeData", ("files",)),
)


def remove_foreign_files(apps, schema_editor):
    """Detach files that do not belong to the owner of the node's workflow."""
    WorkflowNode = apps.get_model("workflows", "WorkflowNode")
    for content_model, model_name, fields in NODE_FILES:
        model = apps.get_model("workflows", model_name)
        owner = WorkflowNode._base_manager.filter(
            data_content_type__app_label="workflows",
            data_content_type__model=content_model,
            data_object_id=OuterRef(f"{content_model}_id"),
        ).values("workflow__user_id")[:1]
        for field in fields:
            through = getattr(model, field).through._base_manager
            foreign = (
                through.annotate(owner_id=Subquery(owner))
                .filter(owner_id__isnull=False)
                .exclude(file__user_id=F("owner_id"))
                .values_list("pk", flat=True)
            )
            through.filter(pk__in=list(foreign)).delete()


class Migration(migrations.Migration):

    dependencies = [
        ("workflows", "0075_alter_stepnodedata_rag_mode"),
        ("contenttypes", "0002_remove_content_type_name"),
        ("files", "0032_file_status_stored"),
    ]

    operations = [
        migrations.RunPython(
            remove_foreign_files, migrations.RunPython.noop, elidable=True
        ),
    ]
