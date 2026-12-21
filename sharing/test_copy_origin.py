"""A copy of someone else's item stays unshareable however often it is duplicated."""

from django.contrib.auth import get_user_model
from django.contrib.contenttypes.models import ContentType
from django.test import TestCase
from rest_framework.test import APIClient

from conversations.models import Conversation
from prompts.models import Prompt
from workflows.models import StepNodeData, Workflow, WorkflowNode


class CopyOriginTests(TestCase):
    def setUp(self):
        users = get_user_model().objects
        self.author = users.create_user(email="author@example.test", password="x")
        self.reader = users.create_user(email="reader@example.test", password="x")

    def post(self, user, path, body=None):
        client = APIClient()
        client.force_authenticate(user)
        return client.post(f"/api/{path}/", body or {}, format="json")

    def share(self, owner, recipient, kind, pk):
        body = {
            "contentType": kind,
            "objectId": str(pk),
            "emails": [recipient.email],
        }
        return self.post(owner, "sharing", body).status_code

    def make_workflow(self, prompt):
        workflow = Workflow.objects.create(user=self.author)
        step = StepNodeData.objects.create(prompt=prompt)
        WorkflowNode.objects.create(
            workflow=workflow,
            node_id="node-1",
            node_type="step",
            position_x=0,
            position_y=0,
            data_content_type=ContentType.objects.get_for_model(step),
            data_object_id=step.id,
        )
        return workflow

    def assert_shareable(self, user, recipient, kind, pk, allowed):
        self.assertEqual(self.share(user, recipient, kind, pk), 201 if allowed else 400)
        published = self.post(user, f"{kind}s/{pk}/publish").status_code
        self.assertEqual(published < 400, allowed)

    def test_prompts(self):
        prompt = Prompt.active_objects.create(
            user=self.author, title="Tutor", content="Ask about Yosemite."
        )
        self.share(self.author, self.reader, "prompt", prompt.pk)
        received = self.post(self.reader, f"prompts/{prompt.pk}/clone").data["id"]
        again = self.post(self.reader, f"prompts/{received}/clone").data["id"]
        own = self.post(self.author, f"prompts/{prompt.pk}/clone").data["id"]

        self.assert_shareable(self.reader, self.author, "prompt", again, False)
        self.assert_shareable(self.author, self.reader, "prompt", own, True)

    def test_workflows_and_the_prompts_inside_them(self):
        prompt = Prompt.active_objects.create(
            user=self.author, title="Tutor", content="Ask about Yosemite."
        )
        workflow = self.make_workflow(prompt)
        self.share(self.author, self.reader, "workflow", workflow.pk)
        received = self.post(self.reader, f"workflows/{workflow.pk}/fork").data["id"]
        again = self.post(self.reader, f"workflows/{received}/clone").data["id"]
        own = self.post(self.author, f"workflows/{workflow.pk}/clone").data["id"]
        # The chain of copies may lose a link; who it came from may not.
        Workflow.objects.get(pk=received).delete()

        self.assert_shareable(self.reader, self.author, "workflow", again, False)
        self.assert_shareable(self.author, self.reader, "workflow", own, True)
        copied_prompt = Prompt.active_objects.get(user=self.reader)
        self.assertEqual(copied_prompt.forked_from_user, self.author)

    def test_an_edit_neither_publishes_an_item_nor_clears_its_origin(self):
        original = Workflow.objects.create(user=self.author)
        workflow = Workflow.objects.create(
            user=self.reader, parent=original, forked_from_user=self.author
        )
        chat = Conversation.active_objects.create(
            user=self.reader, file_owner_id=self.author.id
        )
        client = APIClient()
        client.force_authenticate(self.reader)
        for path in (
            f"workflows/{workflow.pk}",
            f"conversations/{chat.conversation_id}",
        ):
            with self.subTest(path=path):
                response = client.patch(
                    f"/api/{path}/",
                    {"is_published": True, "parent": None},
                    format="json",
                )
                self.assertEqual(response.status_code, 200)
                self.assertFalse(response.data["is_published"])
                self.assertTrue(response.data["is_forked"])
        workflow.refresh_from_db()
        self.assertEqual(workflow.parent, original)
