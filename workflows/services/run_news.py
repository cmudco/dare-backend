"""Tells a user how the workflows they started are getting on."""

from django.utils.translation import gettext as _

from notifications.constants import NotificationCategory
from notifications.services import notify, notify_problem, occurrence, settle
from projects.services.project_service import project_holding
from workflows.constants import (
    DEFAULT_FORK_TITLE,
    BatchRunStatus,
    WorkflowKind,
    WorkflowRunStepStatus,
)
from workflows.models import BatchRun, Workflow, WorkflowRun


def _place(workflow: Workflow) -> dict:
    """Where the workflow is found, and the project it belongs to."""
    return {
        "path": f"/workflows/{workflow.pk}/edit",
        "project_id": project_holding(workflow.user_id, "workflows", [workflow.pk]),
    }


def _title(workflow: Workflow) -> str:
    return workflow.title or DEFAULT_FORK_TITLE


def _name(workflow_id: int) -> str:
    return f"workflow:{workflow_id}"


def _result(workflow_id: int) -> str:
    return f"{_name(workflow_id)}:result"


def _waiting(run: WorkflowRun) -> str:
    return f"{_name(run.workflow_id)}:waiting:{run.pk}"


def model_missing(workflow_id: int, llm_id: int | None) -> str:
    """The name of the news that a workflow needs another model than this one, which is
    None once it was removed."""
    return f"{_name(workflow_id)}:model:{llm_id}"


def workflow_deleted(user_id: int, workflow_id: int) -> None:
    settle(user_id, _name(workflow_id))


def _own_run(run_id: int) -> WorkflowRun | None:
    """The run, unless something else speaks for it: a batch for its runs, a chat for
    its panel or council, and step by step the page the user is on."""
    return (
        WorkflowRun.objects.filter(
            pk=run_id,
            batch_run=None,
            is_partial=False,
            workflow__kind=WorkflowKind.USER,
        )
        .select_related("workflow")
        .first()
    )


def announce_end(run_id: int) -> None:
    run = _own_run(run_id)
    if run is None:
        return
    place, title = _place(run.workflow), _title(run.workflow)
    settle(run.user_id, _result(run.workflow_id))
    if run.status == WorkflowRunStepStatus.FAILED:
        notify_problem(
            run.user_id,
            _("Your workflow “{title}” stopped").format(title=title),
            key=occurrence(_result(run.workflow_id)),
            **place,
        )
        return
    notify(
        run.user_id,
        title=_("Your workflow “{title}” is finished").format(title=title),
        message=_("Its results are ready to read."),
        category=NotificationCategory.SUCCESS,
        **place,
    )


def announce_waiting(run_id: int) -> None:
    run = _own_run(run_id)
    if run is None:
        return
    notify(
        run.user_id,
        title=_("Your workflow “{title}” is waiting for you").format(
            title=_title(run.workflow)
        ),
        message=_("Choose how it should go on."),
        category=NotificationCategory.INFO,
        action_label=_("Choose"),
        key=occurrence(_waiting(run)),
        **_place(run.workflow),
    )


def waiting_over(run_id: int) -> None:
    run = WorkflowRun.objects.only("user_id", "workflow_id").get(pk=run_id)
    settle(run.user_id, _waiting(run))


def announce_batch(batch: BatchRun) -> None:
    """One notification for the whole batch, brought up to date as files finish."""
    title, total = _title(batch.workflow), batch.total_files
    done = batch.completed_count + batch.failed_count
    place = {
        **_place(batch.workflow),
        "key": f"{_result(batch.workflow_id)}:{batch.pk}",
    }
    if batch.status == BatchRunStatus.RUNNING:
        notify(
            batch.user_id,
            title=_("Your workflow “{title}” is running").format(title=title),
            message=_("{done} of {total} files done.").format(done=done, total=total),
            category=NotificationCategory.INFO,
            progress=100 * done // total,
            **place,
        )
        return
    settle(batch.user_id, _result(batch.workflow_id))
    if batch.failed_count:
        notify_problem(
            batch.user_id,
            _("Your workflow “{title}” didn't finish {failed} of {total} files").format(
                title=title, failed=batch.failed_count, total=total
            ),
            **place,
        )
    else:
        notify(
            batch.user_id,
            title=_("Your workflow “{title}” is finished").format(title=title),
            message=_("All {total} files are done.").format(total=total),
            category=NotificationCategory.SUCCESS,
            **place,
        )
