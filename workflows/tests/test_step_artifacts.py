"""Artifacts made by workflow steps: the tools, the PDF bridge and serialization."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from asgiref.sync import async_to_sync
from django.contrib.contenttypes.models import ContentType
from django.test import SimpleTestCase, TestCase, TransactionTestCase

from artifacts.constants import ARTIFACT_TOOL_NAMES, ArtifactKind
from artifacts.models import Artifact, ArtifactGroup
from artifacts.services.artifact_service import (create_artifact_sync,
                                                 create_artifact_version_sync)
from conversations.constants import RagMode
from conversations.models import Conversation, Message
from conversations.services.tool_execution_service import (
    ToolExecutionContext, ToolExecutionService)
from core.services.dtos.builder import (ARTIFACT_MIN_MAX_TOKENS,
                                        LLMQueryRequestBuilder)
from core.services.tool_loop.binding import ArtifactHost
from feature_flags.constants import ENABLE_ARTIFACTS
from feature_flags.models import FeatureFlag
from mcp.models import MCPServer
from mcp.services.artifact_bridge import (BridgeStatus,
                                          maybe_create_pdf_artifact)
from users.models import User
from core.services.tool_loop.policy import RunFreely
from workflows.constants import WorkflowRunStepStatus
from workflows.handlers.step_handler import StepNodeHandler
from workflows.models import (StepNodeData, Workflow, WorkflowNode,
                              WorkflowRun, WorkflowRunStep)
from workflows.services.citation_serialization import serialize_step_artifacts
from workflows.services.tool_loop_binding import WorkflowToolLoopStore


def _make_run_step(user):
    workflow = Workflow.objects.create(user=user)
    run = WorkflowRun.objects.create(workflow=workflow, user=user)
    step_data = StepNodeData.objects.create()
    node = WorkflowNode.objects.create(
        workflow=workflow,
        node_id="node-1",
        node_type="step",
        position_x=0,
        position_y=0,
        data_content_type=ContentType.objects.get_for_model(step_data),
        data_object_id=step_data.id,
    )
    return WorkflowRunStep.objects.create(
        workflow_run=run,
        step_node=node,
        order=1,
        status=WorkflowRunStepStatus.RUNNING,
    )


def _workflow_host(run_step):
    return ArtifactHost(
        workflow_run_step=run_step,
        event_context={
            "workflowRunId": run_step.workflow_run_id,
            "nodeId": "node-1",
            "runStepId": run_step.id,
        },
    )


async def _make_visual(host, sent):
    """Let a step call ``make`` through the execution service, as the loop does."""

    async def send(event):
        sent.append(event)

    ctx = ToolExecutionContext(
        message=None,
        conversation=None,
        user=None,
        send_callback=send,
        emitter=None,
        store=SimpleNamespace(),
        policy=RunFreely(),
        offered_tools=frozenset({"make"}),
        artifact_host=host,
        position=12,
    )
    arguments = {"kind": "visual", "title": "Revenue", "source": "bars({})"}
    return await ToolExecutionService()._execute_dare("make", arguments, ctx)


class WorkflowArtifactToolTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            email="wf-artifacts@example.com", password="password"
        )
        self.run_step = _make_run_step(self.user)

    def test_what_a_step_makes_belongs_to_it_and_its_event_names_it(self):
        host, sent = _workflow_host(self.run_step), []

        raw, content, is_error = async_to_sync(_make_visual)(host, sent)

        self.assertFalse(is_error, content)
        artifact = Artifact.active_objects.get()
        self.assertEqual(artifact.workflow_run_step, self.run_step)
        self.assertEqual(artifact.group.workflow_run_step, self.run_step)
        self.assertEqual((artifact.conversation, artifact.message), (None, None))
        self.assertEqual(artifact.owner, self.user)
        [listed] = serialize_step_artifacts(self.run_step)
        self.assertEqual(
            sent, [{"type": "artifact_saved", **host.event_context, **listed}]
        )
        self.assertEqual((listed["kind"], listed["position"]), ("visual", 12))
        self.assertIsNone(listed["conversationId"])
        # Nobody reports from a workflow, so the model must not say it was checked.
        self.assertIn("Nobody has confirmed", content)

    def test_a_step_lists_older_versions_with_their_content(self):
        first = create_artifact_sync(
            conversation=None,
            message=None,
            workflow_run_step=self.run_step,
            title="Revenue",
            content="one",
            kind=ArtifactKind.CHART,
            source_tool="create_chart",
        )
        create_artifact_version_sync(first, content="two")

        listed = serialize_step_artifacts(self.run_step)

        self.assertEqual([row["content"] for row in listed], ["one", "two"])


class WorkflowArtifactBridgeTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            email="wf-bridge@example.com", password="password"
        )
        self.run_step = _make_run_step(self.user)

    def test_a_pdf_rendered_again_is_a_new_version_on_the_run_step(self):
        sent = []

        async def send(payload):
            sent.append(payload)

        result = {
            "structuredContent": {
                "url": "http://127.0.0.1:8090/artifacts/a.pdf",
                "mimeType": "application/pdf",
            }
        }
        with (
            patch(
                "mcp.services.artifact_bridge._get_server",
                new=AsyncMock(
                    return_value=MCPServer(remote_url="http://127.0.0.1:8090/mcp")
                ),
            ),
            patch(
                "mcp.services.artifact_bridge._fetch_pdf",
                new=AsyncMock(return_value=b"%PDF-1.4 test"),
            ),
        ):
            for replaced_by_a_page in (False, False, True):
                if replaced_by_a_page:
                    create_artifact_version_sync(
                        Artifact.active_objects.get(version=2),
                        kind=ArtifactKind.PAGE,
                        content="<h1>Memo</h1>",
                    )
                outcome = async_to_sync(maybe_create_pdf_artifact)(
                    result,
                    host=_workflow_host(self.run_step),
                    arguments={
                        "content": "subject: FY27 Memo\n$quill: cmu_memo@0.1.0"
                    },
                    server_slug="quillmark",
                    tool_name="create_document",
                    send_callback=send,
                )

        self.assertEqual(outcome.status, BridgeStatus.CREATED)
        self.assertEqual(outcome.artifact["filename"], "fy27_memo.pdf")
        artifact = Artifact.active_objects.get(id=outcome.artifact["artifact_id"])
        self.assertEqual(artifact.workflow_run_step_id, self.run_step.id)
        self.assertIsNone(artifact.conversation_id)
        self.assertEqual(artifact.kind, ArtifactKind.PDF)
        self.assertEqual(
            [(event["type"], event["version"], event["content"]) for event in sent],
            [("artifact_saved", version, None) for version in (1, 2, 4)],
        )
        self.assertEqual({event["groupId"] for event in sent}, {artifact.group_id})
        self.assertEqual({event["runStepId"] for event in sent}, {self.run_step.id})


class WorkflowArtifactReRunTests(TestCase):
    def test_clear_prior_tool_calls_removes_step_artifacts(self):
        user = User.objects.create_user(
            email="wf-rerun@example.com", password="password"
        )
        run_step = _make_run_step(user)
        async_to_sync(_make_visual)(_workflow_host(run_step), [])
        self.assertEqual(
            Artifact.active_objects.filter(workflow_run_step=run_step).count(), 1
        )

        WorkflowToolLoopStore(run_step).clear_prior_tool_calls_sync()

        self.assertEqual(
            Artifact.active_objects.filter(workflow_run_step=run_step).count(), 0
        )
        self.assertEqual(
            ArtifactGroup.active_objects.filter(workflow_run_step=run_step).count(), 0
        )


class WorkflowArtifactsFlagTests(TransactionTestCase):
    def test_a_step_makes_nothing_while_the_feature_is_off(self):
        user = User.objects.create_user(email="wf-flag@example.com", password="x")
        run_step = _make_run_step(user)
        step = run_step.step_node.data_object
        step.enable_artifacts = True
        context = SimpleNamespace(
            workflow_run=run_step.workflow_run, batch_file_id=None
        )
        flag, _ = FeatureFlag.objects.get_or_create(key=ENABLE_ARTIFACTS)
        for is_on in (True, False):
            with self.subTest(is_on=is_on):
                FeatureFlag.objects.filter(pk=flag.pk).update(default_enabled=is_on)
                config = async_to_sync(StepNodeHandler()._get_step_execution_config)(
                    step, context
                )
                self.assertEqual(config["enable_artifacts"], is_on)


class WorkflowBuilderArtifactsTests(SimpleTestCase):
    def test_artifacts_enabled_adds_tool_slugs_and_raises_token_floor(self):
        request = LLMQueryRequestBuilder.from_workflow_data(
            message="make a chart",
            user=SimpleNamespace(id=1),
            llm=SimpleNamespace(supports_tools=True),
            max_tokens=2048,
            rag_mode=RagMode.NAIVE,
            artifacts_enabled=True,
        )
        self.assertTrue(ARTIFACT_TOOL_NAMES <= set(request.dare_tool_slugs))
        self.assertEqual(request.generation.max_tokens, ARTIFACT_MIN_MAX_TOKENS)

    def test_artifacts_disabled_keeps_step_toolless(self):
        request = LLMQueryRequestBuilder.from_workflow_data(
            message="plain step",
            user=SimpleNamespace(id=1),
            llm=SimpleNamespace(supports_tools=True),
            max_tokens=2048,
            rag_mode=RagMode.NAIVE,
        )
        self.assertEqual(request.dare_tool_slugs, ())
        self.assertEqual(request.generation.max_tokens, 2048)

    def test_a_model_without_tools_gets_none_and_searches_up_front(self):
        request = LLMQueryRequestBuilder.from_workflow_data(
            message="make a chart",
            user=SimpleNamespace(id=1),
            llm=SimpleNamespace(supports_tools=False),
            max_tokens=2048,
            embedding_ids=[4],
            rag_mode=RagMode.AGENTIC,
            mcp_server_ids=[3],
            artifacts_enabled=True,
        )
        self.assertEqual(request.dare_tool_slugs, ())
        self.assertEqual(request.mcp_server_ids, ())
        self.assertEqual(request.context.rag_mode, RagMode.ADVANCED)
        self.assertEqual(request.generation.max_tokens, 2048)
