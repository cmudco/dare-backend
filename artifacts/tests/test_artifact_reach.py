"""Artifact tools work on the artifacts of the chat or workflow run they serve."""

from unittest.mock import AsyncMock

from asgiref.sync import async_to_sync
from django.contrib.auth import get_user_model
from django.contrib.contenttypes.models import ContentType
from django.test import TestCase

from artifacts.constants import ArtifactType
from artifacts.models import Artifact
from artifacts.services.artifact_service import create_artifact_sync
from artifacts.services.artifact_tool_executor import artifact_tool_executor
from conversations.constants import SenderType
from conversations.models import Conversation, Message
from core.services.tool_loop.binding import ArtifactHost
from workflows.models import (
    StepNodeData,
    Workflow,
    WorkflowNode,
    WorkflowRun,
    WorkflowRunStep,
)

EDITS = {
    "update_artifact": {"content": "Trail: Upper Yosemite Fall"},
    "update_artifact_inline": {"old_str": "Mist", "new_str": "Upper Yosemite Fall"},
}


class ArtifactReachTests(TestCase):
    def setUp(self):
        users = get_user_model().objects
        self.user = users.create_user(email="ranger@example.test", password="x")
        self.other = users.create_user(email="visitor@example.test", password="x")

    def chat(self, user):
        conversation = Conversation.active_objects.create(user=user)
        message = Message.active_objects.create(
            conversation=conversation, sender_type=SenderType.AI_ASSISTANT, message=""
        )
        return ArtifactHost(message=message, conversation=conversation)

    def run_steps(self, user):
        """Two steps of one workflow run, as artifact hosts."""
        workflow = Workflow.objects.create(user=user)
        run = WorkflowRun.objects.create(workflow=workflow, user=user)
        hosts = []
        for order in (1, 2):
            data = StepNodeData.objects.create()
            node = WorkflowNode.objects.create(
                workflow=workflow,
                node_id=f"node-{order}",
                node_type="step",
                position_x=0,
                position_y=0,
                data_content_type=ContentType.objects.get_for_model(data),
                data_object_id=data.id,
            )
            step = WorkflowRunStep.objects.create(
                workflow_run=run, step_node=node, order=order
            )
            hosts.append(ArtifactHost(workflow_run_step=step))
        return hosts

    def make_artifact(self, host):
        return create_artifact_sync(
            conversation=host.conversation,
            message=host.message,
            workflow_run_step=host.workflow_run_step,
            title="Trail",
            content="Trail: Mist",
            artifact_type=ArtifactType.DOCUMENT,
            filename="trail.md",
            content_type="text/markdown",
            source_tool="create_docx",
        )

    def edit(self, tool, artifact, host):
        return async_to_sync(artifact_tool_executor.execute)(
            tool_name=tool,
            arguments={"artifact_id": artifact.id, **EDITS[tool]},
            host=host,
            send_callback=AsyncMock(),
        )

    def test_a_turn_updates_artifacts_of_its_own_chat_or_run(self):
        chat = self.chat(self.user)
        first_step, second_step = self.run_steps(self.user)
        for tool in EDITS:
            for made_by, edited_by in ((chat, chat), (first_step, second_step)):
                with self.subTest(tool=tool, chat=made_by is chat):
                    artifact = self.make_artifact(made_by)
                    result = self.edit(tool, artifact, edited_by)

                    self.assertTrue(result["success"], result)
                    updated = Artifact.active_objects.get(id=result["artifact_id"])
                    self.assertEqual(updated.content, "Trail: Upper Yosemite Fall")
                    self.assertEqual(updated.parent_artifact, artifact)
                    self.assertEqual(updated.conversation, made_by.conversation)
                    self.assertEqual(updated.message, edited_by.message)

    def test_an_inline_edit_continues_from_the_newest_version(self):
        chat = self.chat(self.user)
        artifact = self.make_artifact(chat)
        self.edit("update_artifact", artifact, chat)

        result = async_to_sync(artifact_tool_executor.execute)(
            tool_name="update_artifact_inline",
            arguments={"artifact_id": artifact.id, "old_str": "Upper ", "new_str": ""},
            host=chat,
            send_callback=AsyncMock(),
        )

        self.assertTrue(result["success"], result)
        newest = Artifact.active_objects.get(id=result["artifact_id"])
        self.assertEqual((newest.version, newest.content), (3, "Trail: Yosemite Fall"))

    def test_artifacts_from_elsewhere_are_not_found(self):
        elsewhere = (
            self.chat(self.other),
            self.chat(self.user),
            self.run_steps(self.other)[0],
        )
        artifacts = [self.make_artifact(host) for host in elsewhere]
        for host in (self.chat(self.user), self.run_steps(self.user)[0]):
            for artifact in artifacts:
                for tool in EDITS:
                    with self.subTest(tool=tool, artifact=artifact.id):
                        result = self.edit(tool, artifact, host)
                        self.assertFalse(result["success"])
                        self.assertIn("not found", result["error"])
        self.assertEqual(Artifact.active_objects.count(), len(artifacts))
