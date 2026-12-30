"""Closes runs and batches whose web process is gone."""

import logging
from datetime import timedelta

from django.db.models import Exists, OuterRef, Q
from django.utils import timezone

from workflows.constants import BatchRunStatus, WorkflowKind, WorkflowRunStepStatus
from workflows.models import BatchRun, WorkflowRun
from workflows.services.run_liveness import LIVE_RUNS
from workflows.services.run_status import RunStatusManager, end_batch

logger = logging.getLogger(__name__)

# Between creating or resuming a run and executing it, no process has marked it yet;
# the same goes for a batch between its last run and its own end.
HANDOVER = timedelta(minutes=2)
INTERRUPTED_ERROR = (
    "This run stopped before it finished because the server restarted. Run it again."
)


def close_interrupted_runs(workflow_id: int | None = None) -> int:
    """End what a restart cut off, for one workflow or all; returns how many runs."""
    settled_before = timezone.now() - HANDOVER
    # Step by step runs wait for the user between steps, panels answer in their chat.
    runs = WorkflowRun.objects.filter(
        ended_at=None,
        is_partial=False,
        workflow__kind=WorkflowKind.USER,
        updated_at__lt=settled_before,
    ).exclude(status=WorkflowRunStepStatus.PENDING_HUMAN_INPUT)
    under_way = WorkflowRun.objects.filter(batch_run=OuterRef("pk")).filter(
        Q(ended_at=None) | Q(ended_at__gte=settled_before)
    )
    batches = BatchRun.objects.filter(
        ~Exists(under_way),
        status=BatchRunStatus.RUNNING,
        created_at__lt=settled_before,
    )
    if workflow_id is not None:
        runs = runs.filter(workflow_id=workflow_id)
        batches = batches.filter(workflow_id=workflow_id)

    for batch in batches:
        batch.completed_count = batch.workflow_runs.filter(
            status=WorkflowRunStepStatus.COMPLETED
        ).count()
        batch.failed_count = batch.total_files - batch.completed_count
        batch.save(update_fields=["completed_count", "failed_count"])
        end_batch(batch)

    open_runs = list(runs)
    live = LIVE_RUNS.running(run.pk for run in open_runs)
    interrupted = [run for run in open_runs if run.pk not in live]
    for run in interrupted:
        logger.warning("Workflow run %s lost its process", run.pk)
        # Every step may be done already: then only the run's own end was missed.
        failed = RunStatusManager.recompute(run) == WorkflowRunStepStatus.RUNNING
        RunStatusManager.end(run, failed=failed, error_message=INTERRUPTED_ERROR)
    return len(interrupted)
