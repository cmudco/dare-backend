"""A run stays with the workflow it was started on."""

from asgiref.sync import async_to_sync
from django.test import TransactionTestCase
from rest_framework.test import APIClient

from users.models import User
from workflows.models import Workflow, WorkflowRun
from workflows.services.workflow_run_repository import WorkflowRunRepository


class RunOwnershipTests(TransactionTestCase):
    def setUp(self):
        self.user, self.other = (
            User.objects.create_user(email=f"{name}@example.test")
            for name in ("runner", "other")
        )
        self.own = Workflow.objects.create(user=self.user)
        self.foreign = Workflow.objects.create(user=self.other)

    def _partial_run(self, workflow):
        return WorkflowRun.objects.create(
            workflow=workflow, user=self.user, is_partial=True
        )

    def test_the_api_reads_runs_and_never_moves_them(self):
        run = self._partial_run(self.own)
        client = APIClient()
        client.force_authenticate(self.user)
        url = f"/api/workflow-runs/{run.pk}/"

        self.assertEqual(client.get(url).data["workflow"], self.own.pk)
        for method in (client.patch, client.put):
            response = method(url, {"workflow": self.foreign.pk}, format="json")
            self.assertEqual(response.status_code, 405)

        run.refresh_from_db()
        self.assertEqual(run.workflow_id, self.own.pk)

    def test_a_partial_run_continues_only_on_the_users_own_workflow(self):
        continues = async_to_sync(WorkflowRunRepository.get_existing_partial_run)
        run = self._partial_run(self.own)
        self._partial_run(self.foreign)

        self.assertEqual(continues(self.own.pk, self.user), run)
        self.assertIsNone(continues(self.foreign.pk, self.user))
