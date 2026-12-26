from datetime import timedelta

from django.db import migrations
from django.db.models import F
from django.utils import timezone


def close_stuck_runs(apps, schema_editor):
    """Runs that restarts cut off long ago were only closed when someone looked.

    They are closed quietly here, so the sweep that tells users about interrupted
    runs starts with none from the past.
    """
    before = timezone.now() - timedelta(hours=1)
    stuck = (
        apps.get_model("workflows", "WorkflowRun")
        .objects.filter(
            ended_at=None,
            is_partial=False,
            workflow__kind="user",
            created_at__lt=before,
        )
        .exclude(status="pending_human_input")
    )
    apps.get_model("workflows", "WorkflowRunStep").objects.filter(
        workflow_run__in=stuck, status__in=("pending", "running")
    ).update(status="failed")
    stuck.filter(status="running").update(status="failed")
    stuck.update(ended_at=F("updated_at"))
    apps.get_model("workflows", "BatchRun").objects.filter(
        status="running", created_at__lt=before
    ).update(status="failed", ended_at=F("updated_at"))


class Migration(migrations.Migration):
    dependencies = [("workflows", "0077_workflow_forked_from_user")]

    operations = [migrations.RunPython(close_stuck_runs, migrations.RunPython.noop)]
