"""What a model gets back from its three tools, and what they save and send."""

import asyncio
from unittest.mock import patch

from asgiref.sync import async_to_sync
from django.contrib.auth import get_user_model
from django.contrib.contenttypes.models import ContentType
from django.test import TransactionTestCase

from artifacts.constants import SAVED, ArtifactKind
from artifacts.models import Artifact
from artifacts.services.artifact_service import create_artifact_sync
from artifacts.services.artifact_tools import _IN_THE_REPLY, ARTIFACT_TOOLS
from artifacts.services.reports import deliver_report
from conversations.constants import SenderType
from conversations.models import Conversation, Message
from core.services.tool_loop.binding import ArtifactHost
from core.services.tool_loop.tool import ToolError, ToolTurn
from skills.services.library import get_skill
from workflows.models import (
    StepNodeData,
    Workflow,
    WorkflowNode,
    WorkflowRun,
    WorkflowRunStep,
)

TOOLS = {tool.name: tool for tool in ARTIFACT_TOOLS}
VISUAL = {
    "kind": "visual",
    "title": "Park visits",
    "source": "bars({ title: 'Zion grew', rows: [['Zion', 4.95]] })",
    "replaces": None,
}


class ArtifactToolTests(TransactionTestCase):
    def setUp(self):
        users = get_user_model().objects
        self.user = users.create_user(email="ranger@example.test", password="x")
        self.other = users.create_user(email="visitor@example.test", password="x")
        self.chat = self.new_chat(self.user)
        self.events = []

    def new_chat(self, user):
        conversation = Conversation.active_objects.create(user=user)
        message = Message.active_objects.create(
            conversation=conversation, sender_type=SenderType.AI_ASSISTANT, message=""
        )
        return ArtifactHost(message=message, conversation=conversation)

    def new_run(self, user):
        """Two steps of one workflow run, as hosts."""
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

    def call(self, name, arguments, host=None, reports=None, position=0):
        """``reports``: what the browser answers, as a list of one; None: no browser."""

        async def send(event):
            self.events.append(event)
            if reports:
                deliver_report(event["id"], reports[0])

        self.turn = ToolTurn(
            host=host or self.chat,
            send=send,
            position=position,
            is_watched=reports is not None,
        )
        return async_to_sync(TOOLS[name].call)(arguments, self.turn)

    def refusal(self, name, arguments, **options):
        with self.assertRaises(ToolError) as caught:
            self.call(name, arguments, **options)
        return str(caught.exception)

    def old_chart(self, host=None):
        host = host or self.chat
        return create_artifact_sync(
            conversation=host.conversation,
            message=host.message,
            workflow_run_step=host.workflow_run_step,
            title="Visits",
            content='{"title": "Visits", "type": "bar"}',
            kind=ArtifactKind.CHART,
            source_tool="create_chart",
        )

    def test_a_made_visual_is_saved_sent_and_confirmed(self):
        answer = self.call("make", VISUAL, reports=[None], position=42)

        artifact = Artifact.active_objects.get()
        self.assertEqual(artifact.content, VISUAL["source"])
        self.assertEqual((artifact.kind, artifact.version), ("visual", 1))
        self.assertEqual((artifact.message, artifact.position), (self.chat.message, 42))
        [event] = self.events
        self.assertEqual(
            (event["type"], event["id"], event["position"], event["content"]),
            ("artifact_saved", artifact.id, 42, VISUAL["source"]),
        )
        self.assertEqual(
            answer,
            f"Made as artifact {artifact.id}. The user sees it. {_IN_THE_REPLY}",
        )

    def test_every_call_keeps_the_id_of_the_version_it_saved(self):
        kept = []

        def saved(run, name, arguments, **options):
            answer = run(name, arguments, **options)
            kept.append(self.turn.kept.get(SAVED))
            return answer

        saved(self.call, "make", VISUAL)
        again = {**VISUAL, "replaces": kept[0]}
        change = {"artifact_id": kept[0], "title": "Parks"}
        for name, arguments in (("make", again), ("change", change)):
            answer = saved(self.call, name, arguments)
            self.assertIn("of the same thing", answer)
        saved(self.refusal, "make", again, reports=["rows is not a list"])
        saved(self.refusal, "make", {**VISUAL, "replaces": 0})

        versions = Artifact.active_objects.order_by("id").values_list("id", flat=True)
        self.assertEqual(kept, [*versions, None])

    def test_everything_but_a_visual_has_a_download(self):
        answer = self.call("make", {**VISUAL, "kind": "slides"}, reports=[None])

        self.assertIn("The user sees it, with a button to download it.", answer)

    def test_a_replacement_is_the_next_version_whatever_version_was_named(self):
        self.call("make", VISUAL)
        first = Artifact.active_objects.get()
        for source in ("two", "three"):
            replaced = {"kind": "page", "source": source, "replaces": first.id}
            self.call("make", {**VISUAL, **replaced})

        newest = Artifact.active_objects.get(version=3)
        self.assertEqual((newest.group, newest.content), (first.group, "three"))
        self.assertEqual(newest.kind, ArtifactKind.PAGE)
        self.assertEqual(self.events[-1]["id"], newest.id)

    def test_a_page_that_replaces_code_keeps_nothing_of_the_code(self):
        code = create_artifact_sync(
            conversation=self.chat.conversation,
            message=None,
            title="visits.py",
            content="print(4.95)",
            kind=ArtifactKind.CODE,
            language="python",
            metadata={"source_hash": "abc"},
            source_tool="code_block",
        )

        self.call("make", {**VISUAL, "kind": "page", "replaces": code.id})

        page = Artifact.active_objects.get(version=2)
        self.assertEqual((page.language, page.metadata), (None, {}))

    def test_a_change_edits_the_newest_version_also_of_an_older_kind(self):
        chart = self.old_chart()
        self.call("change", {"artifact_id": chart.id, "title": "Trips", "edits": []})
        edits = [{"old": '"bar"', "new": '"line"'}]

        answer = self.call(
            "change", {"artifact_id": chart.id, "title": None, "edits": edits}
        )

        newest = Artifact.active_objects.get(version=3)
        self.assertEqual(newest.content, '{"title": "Visits", "type": "line"}')
        self.assertEqual((newest.title, newest.kind), ("Trips", ArtifactKind.CHART))
        self.assertIn(f"artifact {newest.id}.", answer)

    def test_a_change_that_changes_nothing_or_does_not_fit_saves_nothing(self):
        chart = self.old_chart()
        for title, edits, reason in (
            (None, [], "give a new title, edits or both"),
            ("Trips", [{"old": "pie", "new": "bar"}], "old occurs 0 times"),
        ):
            with self.subTest(reason=reason):
                arguments = {"artifact_id": chart.id, "title": title, "edits": edits}
                self.assertIn(reason, self.refusal("change", arguments))
        self.assertEqual(Artifact.active_objects.count(), 1)
        self.assertEqual(self.events, [])

    def test_a_failure_in_the_browser_tells_the_model_how_to_repair_it(self):
        refusal = self.refusal("make", VISUAL, reports=["rows is not a list"])

        artifact = Artifact.active_objects.get()
        self.assertIn("rows is not a list", refusal)
        self.assertIn(f"with make and replaces {artifact.id}", refusal)

    def test_without_a_report_nothing_is_said_to_work(self):
        with patch("artifacts.services.reports.REPORT_TIMEOUT_SECONDS", 0.01):
            silent = self.call("make", VISUAL, reports=[])
        unwatched = self.call("make", VISUAL)

        for answer in (silent, unwatched):
            self.assertIn("Nobody has confirmed yet that it works", answer)
            self.assertNotIn("The user sees it", answer)

    def test_only_a_watched_kind_that_runs_is_waited_for(self):
        chart = self.old_chart()
        renamed = {"artifact_id": chart.id, "title": "Trips", "edits": []}
        with patch.object(asyncio, "wait") as wait:
            self.call("make", VISUAL)
            self.call("change", renamed, reports=[])
        wait.assert_not_called()

    def test_a_skill_is_read_by_its_name(self):
        self.assertEqual(
            self.call("use_skill", {"name": "page"}), get_skill("page").text
        )
        self.assertIn(
            "visual, page, slides, document",
            self.refusal("use_skill", {"name": "poster"}),
        )

    def test_a_step_reaches_what_its_run_made(self):
        first_step, second_step = self.new_run(self.user)
        chart = self.old_chart(first_step)

        self.call(
            "change",
            {"artifact_id": chart.id, "title": "Trips", "edits": []},
            host=second_step,
        )

        newest = Artifact.active_objects.get(version=2)
        self.assertEqual(newest.group, chart.group)
        self.assertIsNone(newest.conversation)

    def test_things_made_elsewhere_are_not_found(self):
        elsewhere = (
            self.new_chat(self.other),
            self.new_chat(self.user),
            self.new_run(self.other)[0],
        )
        charts = [self.old_chart(host) for host in elsewhere]
        for host in (self.chat, self.new_run(self.user)[0]):
            for chart in charts:
                for name, arguments in (
                    ("make", {**VISUAL, "replaces": chart.id}),
                    ("change", {"artifact_id": chart.id, "title": "Mine", "edits": []}),
                ):
                    with self.subTest(tool=name, chart=chart.id):
                        self.assertEqual(
                            self.refusal(name, arguments, host=host),
                            f"There is no artifact {chart.id} here.",
                        )
        self.assertEqual(Artifact.active_objects.count(), len(charts))

    def test_a_turn_without_a_chat_or_a_run_makes_nothing(self):
        for name, arguments in (
            ("make", VISUAL),
            ("change", {"artifact_id": self.old_chart().id, "title": "Mine"}),
        ):
            with self.subTest(tool=name):
                refusal = self.refusal(name, arguments, host=ArtifactHost())
                self.assertEqual(refusal, "Nothing can be made here.")
        self.assertEqual(Artifact.active_objects.count(), 1)
