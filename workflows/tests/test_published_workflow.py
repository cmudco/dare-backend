from django.contrib.auth import get_user_model
from django.test import TestCase
from rest_framework.test import APIClient

from workflows.models import Workflow, WorkflowRun


class PublishedWorkflowTests(TestCase):
    def test_a_published_workflow_keeps_its_runs_and_address_with_its_owner(self):
        owner, reader = (
            get_user_model().objects.create_user(email=f"{name}@example.test")
            for name in ("owner", "reader")
        )
        workflow = Workflow.objects.create(user=owner, is_published=True)
        run = WorkflowRun.objects.create(workflow=workflow, user=owner)
        client = APIClient()

        client.force_authenticate(reader)
        shared = client.get("/api/workflows/?shared=true")
        (listed,) = shared.data["results"]
        self.assertEqual(listed["id"], workflow.pk)
        self.assertIsNone(listed["latest_run"])
        self.assertNotIn(owner.email, shared.content.decode())

        client.force_authenticate(owner)
        own = client.get(f"/api/workflows/{workflow.pk}/").data
        self.assertEqual(own["latest_run"]["id"], run.pk)
        self.assertEqual(own["user"], owner.email)
