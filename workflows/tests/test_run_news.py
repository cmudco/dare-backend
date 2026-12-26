"""What a user is told about their workflows, and runs a restart cut off."""

import asyncio
from datetime import timedelta
from unittest.mock import patch

from asgiref.sync import async_to_sync
from django.test import TestCase, override_settings
from django.utils import timezone

from notifications.constants import NotificationCategory
from notifications.models import Notification
from users.models import User
from workflows.constants import BatchRunStatus, WorkflowKind, WorkflowRunStepStatus
from workflows.models import BatchRun, Workflow, WorkflowRun, WorkflowRunStep
from workflows.services.interrupted_runs import close_interrupted_runs
from workflows.services.run_liveness import executing, live_run_ids
from workflows.services.run_news import announce_batch
from workflows.services.run_status import RunStatusManager, end_batch

Status = WorkflowRunStepStatus


class RunNewsTestCase(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(email="runs@example.test")
        self.workflow = Workflow.objects.create(user=self.user)

    def run_with(self, *statuses, started_at=None, **fields):
        fields.setdefault("workflow", self.workflow)
        run = WorkflowRun.objects.create(user=self.user, **fields)
        for order, status in enumerate(statuses):
            WorkflowRunStep.objects.create(
                workflow_run=run, order=order, status=status, started_at=started_at
            )
        return run

    def titles(self):
        return list(Notification.objects.order_by("pk").values_list("title", flat=True))


class RunNewsTests(RunNewsTestCase):
    def test_only_the_end_of_a_run_is_announced_and_only_once(self):
        run = self.run_with(Status.FAILED, Status.RUNNING)
        # One step failed, the next is still under way.
        RunStatusManager.recompute(run)
        self.assertEqual(self.titles(), [])
        # All known steps are done, a router is still to come.
        run.steps.update(status=Status.COMPLETED)
        RunStatusManager.recompute(run)
        self.assertEqual(self.titles(), [])

        RunStatusManager.end(run, failed=False)
        RunStatusManager.end(run, failed=True)
        self.assertEqual(len(self.titles()), 1)
        self.assertIn("is finished", self.titles()[0])

    def test_a_failure_and_a_question_say_so(self):
        RunStatusManager.end(self.run_with(Status.FAILED), failed=True)
        self.assertIn("stopped", self.titles()[-1])
        RunStatusManager.recompute(self.run_with(Status.PENDING_HUMAN_INPUT))
        self.assertIn("is waiting for you", self.titles()[-1])

    def test_runs_someone_else_speaks_for_stay_quiet(self):
        batch = BatchRun.objects.create(workflow=self.workflow, user=self.user)
        panel = Workflow.objects.create(user=self.user, kind=WorkflowKind.ENSEMBLE)
        for fields in ({"batch_run": batch}, {"workflow": panel}, {"is_partial": True}):
            RunStatusManager.end(self.run_with(Status.FAILED, **fields), failed=True)
        self.assertEqual(self.titles(), [])

    def test_a_batch_is_one_notification_from_start_to_end(self):
        batch = BatchRun.objects.create(
            workflow=self.workflow, user=self.user, total_files=4
        )
        announce_batch(batch)
        batch.completed_count = 3
        announce_batch(batch)
        self.assertEqual(Notification.objects.get().progress, 75)

        batch.failed_count = 1
        end_batch(batch)
        ended = Notification.objects.get()
        self.assertIn("didn't finish 1 of 4 files", ended.title)
        self.assertEqual(
            (ended.progress, ended.category), (None, NotificationCategory.WARNING)
        )


@override_settings(
    CACHES={"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}}
)
class InterruptedRunTests(RunNewsTestCase):
    def long_ago(self, row):
        then = timezone.now() - timedelta(hours=2)
        type(row).objects.filter(pk=row.pk).update(created_at=then, updated_at=then)
        return row

    def test_a_run_counts_as_live_only_while_a_process_executes_it(self):
        run = self.run_with(Status.RUNNING)

        async def execute():
            async with executing(run.pk):
                await asyncio.sleep(0.05)

        async_to_sync(execute)()
        self.assertEqual(live_run_ids([run.pk, run.pk + 1]), {run.pk})

    def test_only_a_run_without_a_process_is_closed(self):
        cut_off = self.long_ago(self.run_with(Status.RUNNING))
        missed_its_end = self.long_ago(self.run_with(Status.COMPLETED))
        alive, waiting = (
            self.long_ago(self.run_with(Status.FAILED, Status.RUNNING)),
            self.long_ago(
                self.run_with(
                    Status.PENDING_HUMAN_INPUT, status=Status.PENDING_HUMAN_INPUT
                )
            ),
        )
        just_created = self.run_with(Status.PENDING)
        with patch(
            "workflows.services.interrupted_runs.live_run_ids", return_value={alive.pk}
        ):
            self.assertEqual(close_interrupted_runs(), 2)
        for run in (alive, waiting, just_created):
            run.refresh_from_db()
            self.assertIsNone(run.ended_at)
        cut_off.refresh_from_db()
        missed_its_end.refresh_from_db()
        self.assertEqual(
            (cut_off.status, missed_its_end.status), (Status.FAILED, Status.COMPLETED)
        )
        self.assertIn("server restarted", cut_off.steps.get().error)

    def test_a_batch_ends_after_the_last_run_a_restart_cut_off(self):
        batch = self.long_ago(
            BatchRun.objects.create(
                workflow=self.workflow, user=self.user, total_files=3, completed_count=1
            )
        )
        earlier = timezone.now() - timedelta(hours=1)
        self.run_with(
            Status.COMPLETED, batch_run=batch, status=Status.COMPLETED, ended_at=earlier
        )
        for _ in range(2):
            self.long_ago(self.run_with(Status.RUNNING, batch_run=batch))

        close_interrupted_runs()
        batch.refresh_from_db()
        # Its own process may still be about to end it.
        self.assertEqual(batch.status, BatchRunStatus.RUNNING)

        WorkflowRun.objects.filter(batch_run=batch).update(ended_at=earlier)
        close_interrupted_runs()
        batch.refresh_from_db()
        self.assertEqual(
            (batch.status, batch.completed_count, batch.failed_count),
            (BatchRunStatus.FAILED, 1, 2),
        )
        self.assertEqual(len(self.titles()), 1)
        self.assertIn("didn't finish 2 of 3 files", self.titles()[0])
