import json
from datetime import timedelta
from decimal import Decimal

from django.utils import timezone

from assistant.constants import (
    FILE_START_CHARS,
    GET_CONVERSATION,
    GET_USAGE_BREAKDOWN,
    LIST_MY_CONNECTIONS,
    LIST_MY_FILES,
    LIST_MY_GRAPHS,
    LIST_MY_RESEARCH,
    LIST_MY_WORKFLOWS,
    OFFER_NEXT_STEPS,
    PROPOSE_CHANGES,
)
from assistant.services.account_tools import execute_account_tool, tools_for
from assistant.services.proposal_service import apply_actions, undo_actions
from assistant.tests.test_assistant import AssistantTestCase
from billing.constants import TransactionTypeChoice
from billing.models import Transaction
from conversations.constants import RagMode, SenderType, ToolCallStatus
from conversations.models import Conversation, Message, MessageToolCall
from conversations.services.next_step import next_action
from feature_flags.constants import ENABLE_MCP, ENABLE_RAG, ENABLE_RESEARCH
from feature_flags.models import FeatureFlag
from files.models import File
from knowledge_graph.constants import GraphStatus
from knowledge_graph.models import KnowledgeGraph
from mcp.constants import ExecutionStatus
from mcp.models import MCPServer, MCPToolExecution, UserMCPConnection
from research.constants import AgentRunStatus, StagingItemStatus
from research.models import (
    ResearchAgentRun,
    ResearchProject,
    ResearchSession,
    ResearchStagingItem,
)
from users.constants import InteractionMode
from workflows.constants import WorkflowRunStepStatus
from workflows.models import Workflow, WorkflowRun, WorkflowRunStep


class FeatureToolTests(AssistantTestCase):
    """Each tool reports the asking user's own records, and what went wrong."""

    def call(self, tool, arguments=None, user=None):
        result = execute_account_tool(tool, arguments or {}, user or self.user)
        # What the model reads is the serialized result.
        return json.loads(json.dumps(result))

    def chat(self, **fields):
        return Conversation.active_objects.create(user=self.user, **fields)

    def test_graphs_say_why_they_are_not_finished(self):
        KnowledgeGraph.objects.create(
            user=self.user,
            name="Watergate",
            status=GraphStatus.FAILED,
            error="The model stopped answering.",
            chunks_total=10,
            chunks_done=4,
        )
        found = self.call(LIST_MY_GRAPHS)
        self.assertEqual(found["total"], 1)
        graph = found["graphs"][0]
        self.assertEqual(
            (graph["status"], graph["error"], graph["passages_read"]),
            ("Failed", "The model stopped answering.", "4 of 10"),
        )
        self.assertEqual(self.call(LIST_MY_GRAPHS, user=self.other)["graphs"], [])

    def test_workflows_report_their_latest_run(self):
        workflow = Workflow.objects.create(user=self.user)
        WorkflowRun.objects.create(
            workflow=workflow, user=self.user, status=WorkflowRunStepStatus.COMPLETED
        )
        latest = WorkflowRun.objects.create(
            workflow=workflow, user=self.user, status=WorkflowRunStepStatus.FAILED
        )
        for order, status, error in (
            (0, WorkflowRunStepStatus.COMPLETED, None),
            (1, WorkflowRunStepStatus.FAILED, "No credit left."),
        ):
            WorkflowRunStep.objects.create(
                workflow_run=latest, order=order, status=status, error=error
            )
        run = self.call(LIST_MY_WORKFLOWS)["workflows"][0]["last_run"]
        self.assertEqual(
            (run["status"], run["steps_completed"], run["steps_total"], run["error"]),
            ("Failed", 1, 2, "No credit left."),
        )
        self.assertEqual(self.call(LIST_MY_WORKFLOWS, user=self.other)["workflows"], [])

    def test_research_counts_only_findings_still_waiting(self):
        project = ResearchProject.objects.create(user=self.user, title="Tides")
        for status in (StagingItemStatus.STAGED, StagingItemStatus.APPROVED):
            ResearchStagingItem.objects.create(project=project, status=status)
        ResearchAgentRun.objects.create(
            session=ResearchSession.get_or_create_scout_session(project, self.user),
            project=project,
            user=self.user,
            role="scout",
            mode="scout",
            status=AgentRunStatus.FAILED,
            error="Search is down.",
        )
        found = self.call(LIST_MY_RESEARCH)["projects"][0]
        self.assertEqual(found["findings_waiting_for_review"], 1)
        self.assertEqual(found["last_run"]["error"], "Search is down.")
        self.assertEqual(self.call(LIST_MY_RESEARCH, user=self.other)["projects"], [])

    def test_connections_show_the_last_failure_and_what_can_be_connected(self):
        slack = MCPServer.all_objects.create(name="Slack Test", slug="slack-test")
        MCPServer.all_objects.create(name="Notion Test", slug="notion-test")
        UserMCPConnection.all_objects.create(user=self.user, server=slack)
        MCPToolExecution.all_objects.create(
            user=self.user,
            server=slack,
            tool_name="post_message",
            status=ExecutionStatus.ERROR,
            error_message="Token revoked",
        )
        found = self.call(LIST_MY_CONNECTIONS)
        self.assertEqual(
            [(c["name"], c["last_call"]["error"]) for c in found["connected"]],
            [("Slack Test", "Token revoked")],
        )
        self.assertIn("Notion Test", found["available_to_connect"])
        self.assertNotIn("Slack Test", found["available_to_connect"])
        self.assertEqual(
            self.call(LIST_MY_CONNECTIONS, user=self.other)["connected"], []
        )

    def test_usage_covers_the_asked_period(self):
        for days_ago, tokens in ((0, 100), (40, 900)):
            row = Transaction.objects.create(
                user=self.user,
                type=TransactionTypeChoice.DEBIT,
                amount=Decimal("0"),
                llm=self.llm,
                input_tokens=tokens,
                output_tokens=0,
                cached_input_tokens=tokens // 2,
            )
            Transaction.objects.filter(pk=row.pk).update(
                created_at=timezone.now() - timedelta(days=days_ago)
            )
        self.assertEqual(self.call(GET_USAGE_BREAKDOWN)["input_tokens"], 1000)
        recent = self.call(GET_USAGE_BREAKDOWN, {"period": "30d"})
        self.assertEqual(recent["input_tokens"], 100)
        self.assertEqual(recent["input_tokens_served_from_cache"], 50)
        self.assertEqual(recent["models_by_cost"][0]["model"], "Assistant Test")
        self.assertFalse(
            self.call(GET_USAGE_BREAKDOWN, {"period": "1y"})["success"],
        )

    def test_chat_names_its_graphs_line_up_and_mode(self):
        graph = KnowledgeGraph.objects.create(user=self.user, name="Watergate")
        foreign = KnowledgeGraph.objects.create(user=self.other, name="Secret")
        chat = self.chat(
            selected_graph_ids=[graph.id, foreign.id],
            interaction_mode=InteractionMode.MANUAL,
            last_error={"code": "x", "message": "Overloaded", "at": "2026-12-22"},
        )
        Message.active_objects.create(
            conversation=chat,
            sender_type=SenderType.AI_ASSISTANT,
            llm=self.llm,
            message="Done.",
            deliberation={
                "depth": "council",
                "responders": [{"modelName": "A"}, {"modelName": "B"}],
                "chairman": {"modelName": "C"},
            },
        )
        found = self.call(GET_CONVERSATION, {"conversation_id": chat.conversation_id})
        self.assertEqual(found["knowledge_graphs"], ["Watergate"])
        self.assertEqual(found["interaction_mode"], "Manual")
        self.assertEqual(found["last_error"]["message"], "Overloaded")
        self.assertEqual(
            found["latest_reply_line_up"],
            {"type": "council", "models": ["A", "B"], "chairman": "C"},
        )

    def test_a_chat_says_what_it_waits_for(self):
        chat = self.chat(rag_mode=RagMode.ADVANCED)

        def waiting():
            found = self.call(
                GET_CONVERSATION, {"conversation_id": chat.conversation_id}
            )
            self.assertEqual(found["how_it_searches_files"], "Thorough")
            return found["waiting_for_the_user"]

        self.assertEqual(waiting(), {"tools_to_approve": [], "next_step": None})
        reply = Message.active_objects.create(
            conversation=chat,
            sender_type=SenderType.AI_ASSISTANT,
            next_action=next_action("Read the shuttle page", rounds_capped=False),
        )
        MessageToolCall.objects.create(
            message=reply,
            tool_call_id="1",
            tool_name="web",
            status=ToolCallStatus.AWAITING_CONFIRMATION,
        )
        self.assertEqual(
            waiting(),
            {"tools_to_approve": ["web"], "next_step": "Read the shuttle page"},
        )

    def test_next_steps_must_be_ones_the_app_can_show(self):
        step = {"request": "Make slides from this chat", "outcome": "Six slides."}
        for steps, is_fine in (
            ([step], True),
            ([], False),
            ([step] * 4, False),
            ([{**step, "request": ""}], False),
            ([{**step, "request": "Make slides. " * 20}], False),
            ([{"request": "Make slides"}], False),
            (["Make slides"], False),
        ):
            with self.subTest(steps=steps):
                result = self.call(OFFER_NEXT_STEPS, {"steps": steps})
                self.assertEqual(result["success"], is_fine)

    def test_files_show_how_they_begin_only_when_asked(self):
        File.active_objects.create(
            user=self.user, file="files/a.md", name="a.md", extracted_text="Zion " * 99
        )
        [plain] = self.call(LIST_MY_FILES)["files"]
        self.assertNotIn("starts_with", plain)
        [file] = self.call(LIST_MY_FILES, {"with_start": True})["files"]
        self.assertEqual(file["starts_with"], ("Zion " * 99)[:FILE_START_CHARS])

    def test_tools_follow_the_users_features(self):
        gated = {
            ENABLE_RAG: LIST_MY_GRAPHS,
            ENABLE_RESEARCH: LIST_MY_RESEARCH,
            ENABLE_MCP: LIST_MY_CONNECTIONS,
        }
        for enabled in (True, False):
            for key in gated:
                FeatureFlag.objects.update_or_create(
                    key=key, defaults={"default_enabled": enabled}
                )
            offered = tools_for(self.user)
            self.assertEqual(
                {tool for tool in gated.values() if tool in offered},
                set(gated.values()) if enabled else set(),
            )
            self.assertIn(LIST_MY_WORKFLOWS, offered)


class GraphInChatsTests(AssistantTestCase):
    """Adding a graph to chats, or taking it out, undoes to exactly what was there."""

    def setUp(self):
        super().setUp()
        self.graph = KnowledgeGraph.objects.create(user=self.user, name="Watergate")
        self.without = Conversation.active_objects.create(user=self.user)
        self.having = Conversation.active_objects.create(
            user=self.user,
            selected_graph_ids=[self.graph.id],
            rag_mode=RagMode.GRAPH,
        )
        Conversation.active_objects.filter(pk=self.without.pk).update(
            rag_mode=RagMode.AGENTIC
        )

    def propose(self, kind, name="watergate", chats=None):
        return execute_account_tool(
            PROPOSE_CHANGES,
            {
                "summary": "Graphs",
                "actions": [
                    {
                        "type": kind,
                        "name": name,
                        "conversation_ids": [
                            chat.conversation_id
                            for chat in chats or (self.without, self.having)
                        ],
                    }
                ],
            },
            self.user,
        )

    def picked(self):
        self.without.refresh_from_db()
        self.having.refresh_from_db()
        return self.without.selected_graph_ids, self.having.selected_graph_ids

    def search_modes(self):
        self.picked()
        return self.without.rag_mode, self.having.rag_mode

    def test_add_and_undo(self):
        proposal_id = self.propose("add_graph_to_chats")["proposal_id"]
        applied = apply_actions(self.user, proposal_id)
        self.assertEqual(self.picked(), ([self.graph.id], [self.graph.id]))
        self.assertEqual(self.search_modes(), (RagMode.GRAPH, RagMode.GRAPH))
        self.assertIn(
            "1 chat already used this graph.", applied.plan["actions"][0]["notes"]
        )
        undo_actions(self.user, proposal_id)
        self.assertEqual(self.picked(), ([], [self.graph.id]))
        self.assertEqual(self.search_modes(), (RagMode.AGENTIC, RagMode.GRAPH))

    def test_remove_and_undo(self):
        proposal_id = self.propose("remove_graph_from_chats")["proposal_id"]
        apply_actions(self.user, proposal_id)
        self.assertEqual(self.picked(), ([], []))
        self.assertEqual(self.search_modes(), (RagMode.AGENTIC, RagMode.ADVANCED))
        undo_actions(self.user, proposal_id)
        self.assertEqual(self.picked(), ([], [self.graph.id]))
        self.assertEqual(self.search_modes(), (RagMode.AGENTIC, RagMode.GRAPH))

    def test_a_graph_deleted_since_is_not_brought_back_by_undo(self):
        proposal_id = self.propose("remove_graph_from_chats")["proposal_id"]
        apply_actions(self.user, proposal_id)
        self.graph.delete()
        undone = undo_actions(self.user, proposal_id)
        self.assertEqual(self.picked(), ([], []))
        self.assertEqual(
            undone.plan["actions"][0]["notes"],
            ["The knowledge graph no longer exists."],
        )

    def test_undo_reaches_a_chat_deleted_since(self):
        proposal_id = self.propose("add_graph_to_chats")["proposal_id"]
        apply_actions(self.user, proposal_id)
        chat = Conversation._base_manager.filter(pk=self.without.pk)
        chat.update(is_deleted=True)
        undo_actions(self.user, proposal_id)
        self.assertEqual(chat.get().selected_graph_ids, [])

    def test_a_shared_name_or_a_feature_that_is_off_is_refused(self):
        FeatureFlag.objects.update_or_create(
            key=ENABLE_RAG, defaults={"default_enabled": True}
        )
        self.assertTrue(self.propose("add_graph_to_chats")["success"])
        twin = KnowledgeGraph.objects.create(user=self.user, name="WATERGATE")
        self.assertIn("More than one", self.propose("add_graph_to_chats")["error"])
        twin.delete()
        FeatureFlag.objects.filter(key=ENABLE_RAG).update(default_enabled=False)
        self.assertIn("turned off", self.propose("add_graph_to_chats")["error"])

    def test_another_users_graph_or_chat_is_refused(self):
        KnowledgeGraph.objects.create(user=self.other, name="Secret")
        theirs = Conversation.active_objects.create(user=self.other)
        self.assertFalse(self.propose("add_graph_to_chats", name="Secret")["success"])
        self.assertFalse(self.propose("add_graph_to_chats", chats=[theirs])["success"])
