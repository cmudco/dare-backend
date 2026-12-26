"""Ask DARE using the DARE MCP: what each interaction mode lets it do, and the
card the user agrees to."""

from unittest.mock import patch

from assistant.constants import (
    PROPOSE_CHANGES,
    RUN_ACTION,
    SEARCH_ACTIONS,
    ProposalActionType,
    ProposalStatus,
)
from assistant.domain.change_plan import parse_change_plan
from assistant.models import AssistantProposal
from assistant.services.account_tools import execute_account_tool, tools_for
from assistant.services.thread_service import finish_turn
from assistant.tests.test_assistant import AssistantTestCase, ask
from conversations.models import Conversation
from feature_flags.models import FeatureFlag
from files.constants import FileStatus
from files.models import File
from knowledge_graph.models import KnowledgeGraph
from mcp.services import dare_actions
from prompts.models import Prompt
from users.constants import InteractionMode

PROMPT = {"title": "Lab tutor", "content": "You help with lab reports."}


class ActionTestCase(AssistantTestCase):
    def setUp(self):
        super().setUp()
        FeatureFlag.objects.update(default_enabled=True)

    def run_action(self, name, inputs, mode=InteractionMode.AUGMENTED):
        arguments = {"name": name, "inputs": inputs}
        return execute_account_tool(RUN_ACTION, arguments, self.user, mode)

    def press(self, proposal_id, command="apply"):
        url = f"/api/assistant/proposals/{proposal_id}/{command}/"
        return self.client.post(url, {}, format="json").json()


class ModeTests(ActionTestCase):
    def test_augmented_makes_a_card_and_changes_nothing_until_it_is_pressed(self):
        result = self.run_action("create_prompt", PROMPT)
        self.assertEqual(
            (result["applied"], result["waits_for_button"]), (False, "Create prompt")
        )
        self.assertFalse(Prompt.active_objects.filter(user=self.user).exists())
        card = self.press(result["proposal_id"])
        self.assertEqual(card["status"], ProposalStatus.APPLIED)
        self.assertEqual(card["actions"][0]["run"]["page"], "/templates/prompts")
        prompt = Prompt.active_objects.get(user=self.user)
        self.assertEqual(prompt.content, PROMPT["content"])

    def test_pressing_twice_runs_it_once(self):
        proposal_id = self.run_action("create_prompt", PROMPT)["proposal_id"]
        self.press(proposal_id)
        self.press(proposal_id)
        self.assertEqual(Prompt.active_objects.filter(user=self.user).count(), 1)

    def test_automated_does_it_and_the_user_can_take_it_back(self):
        prompt = Prompt.active_objects.create(user=self.user, title="Old", content="A")
        result = self.run_action(
            "edit_prompt",
            {"prompt_id": prompt.pk, "title": "New"},
            InteractionMode.AUTOMATED,
        )
        self.assertTrue(result["applied"])
        prompt.refresh_from_db()
        self.assertEqual(prompt.title, "New")
        self.press(result["proposal_id"], "undo")
        prompt.refresh_from_db()
        self.assertEqual((prompt.title, prompt.content), ("Old", "A"))

    def test_automated_still_asks_before_sharing_or_spending(self):
        chat = Conversation.active_objects.create(user=self.user, title="Mine")
        graph = KnowledgeGraph.objects.create(user=self.user, name="G")
        chat_inputs = {"conversation_id": chat.conversation_id, "is_published": True}
        for name, inputs in (
            ("publish_chat", chat_inputs),
            ("suggest_graph_relationships", {"graph_id": graph.pk}),
        ):
            with self.subTest(name), patch.object(
                dare_actions, "price_now", return_value=0.42
            ):
                result = self.run_action(name, inputs, InteractionMode.AUTOMATED)
                self.assertFalse(result["applied"])
        chat.refresh_from_db()
        self.assertFalse(chat.is_published)
        card = AssistantProposal.active_objects.latest("id").plan["actions"][0]
        self.assertEqual((card["run"]["price_usd"], card["status"]), (0.42, "pending"))

    def test_automated_asks_before_changing_what_others_see(self):
        chat = Conversation.active_objects.create(
            user=self.user, title="Open", is_published=True
        )
        inputs = {"conversation_id": chat.conversation_id, "title": "New"}
        result = self.run_action("change_chat", inputs, InteractionMode.AUTOMATED)
        self.assertFalse(result["applied"])
        chat.refresh_from_db()
        self.assertEqual(chat.title, "Open")

    def test_automated_leaves_what_cannot_be_undone_in_a_plan_to_the_user(self):
        file = File.active_objects.create(
            user=self.user, file="f.pdf", name="f.pdf", status=FileStatus.FAILED
        )
        plan = {
            "summary": "Sort and read",
            "actions": [
                {"type": "add_to_folder", "name": "New", "file_ids": [file.pk]},
                {"type": "reprocess_files", "file_ids": [file.pk]},
            ],
        }
        result = execute_account_tool(
            PROPOSE_CHANGES, plan, self.user, InteractionMode.AUTOMATED
        )
        self.assertFalse(result["applied"])
        proposal = AssistantProposal.active_objects.get(pk=result["proposal_id"])
        self.assertEqual(
            [action["status"] for action in proposal.plan["actions"]],
            ["applied", "pending"],
        )

    def test_manual_only_looks_things_up(self):
        found = execute_account_tool(
            SEARCH_ACTIONS,
            {"query": "create a prompt"},
            self.user,
            InteractionMode.MANUAL,
        )
        self.assertEqual({a["effect"] for a in found["actions"]} - {"reads"}, set())
        refused = self.run_action("create_prompt", PROMPT, InteractionMode.MANUAL)
        self.assertFalse(refused["success"])
        self.assertFalse(AssistantProposal.active_objects.exists())
        answer = self.run_action("list_tags", {}, InteractionMode.MANUAL)
        self.assertTrue(answer["success"])
        self.assertIn(RUN_ACTION, tools_for(self.user, InteractionMode.MANUAL))


class CardTests(ActionTestCase):
    def test_a_mistake_of_the_model_never_reaches_the_user(self):
        for name, inputs in (
            ("create_prompt", {"title": "No text"}),
            ("read_prompt", {"prompt_id": 424242}),
            ("purge_files", {"file_ids": [1]}),
            ("create_graph", {"name": "Empty", "file_ids": []}),
        ):
            with self.subTest(name):
                result = self.run_action(name, inputs, InteractionMode.AUTOMATED)
                self.assertFalse(result["success"])
                self.assertTrue(result["error"])
        self.assertFalse(AssistantProposal.active_objects.exists())

    def test_what_dare_refuses_is_said_on_the_card_and_can_be_tried_again(self):
        file = File.active_objects.create(
            user=self.user, file="f.pdf", name="f.pdf", status=FileStatus.PROCESSED
        )
        inputs = {"name": "Housing", "file_ids": [file.pk]}
        proposal_id = self.run_action("create_graph", inputs)["proposal_id"]
        File.active_objects.filter(pk=file.pk).update(is_deleted=True)
        card = self.press(proposal_id)
        self.assertEqual(card["status"], ProposalStatus.PENDING)
        self.assertTrue(card["actions"][0]["notes"])
        File._base_manager.filter(pk=file.pk).update(is_deleted=False)
        self.assertEqual(self.press(proposal_id)["status"], ProposalStatus.APPLIED)
        self.assertTrue(KnowledgeGraph.objects.filter(user=self.user).exists())

    def test_a_price_that_went_up_needs_a_new_yes(self):
        graph = KnowledgeGraph.objects.create(user=self.user, name="G")
        with patch.object(dare_actions, "price_now") as price, patch.object(
            dare_actions, "run", wraps=dare_actions.run
        ) as run, patch("knowledge_graph.api.views.enqueue"):
            price.return_value = 0.10
            proposal_id = self.run_action(
                "suggest_graph_relationships", {"graph_id": graph.pk}
            )["proposal_id"]
            price.return_value = 0.50
            card = self.press(proposal_id)
            run.assert_not_called()
            action = card["actions"][0]
            self.assertEqual(
                (card["status"], action["run"]["priceUsd"]), ("pending", 0.5)
            )
            self.assertIn("price went up", action["notes"][0])
            self.assertEqual(self.press(proposal_id)["status"], ProposalStatus.APPLIED)

    def test_a_refused_undo_says_why_and_stays_done(self):
        prompt = Prompt.active_objects.create(user=self.user, title="Old", content="A")
        inputs = {"prompt_id": prompt.pk, "title": "New"}
        result = self.run_action("edit_prompt", inputs, InteractionMode.AUTOMATED)
        Prompt.active_objects.filter(pk=prompt.pk).update(title="By hand")
        card = self.press(result["proposal_id"], "undo")
        self.assertEqual(card["status"], ProposalStatus.APPLIED)
        self.assertIn("changed again since", card["actions"][0]["notes"][0])

    def test_someone_elses_card_cannot_be_pressed(self):
        proposal_id = self.run_action("create_prompt", PROMPT)["proposal_id"]
        self.client.force_authenticate(self.other)
        response = self.client.post(f"/api/assistant/proposals/{proposal_id}/apply/")
        self.assertEqual(response.status_code, 404)

    def test_the_next_question_knows_what_became_of_a_card(self):
        turn = ask(self.user, "Make me a prompt")
        result = self.run_action("create_prompt", PROMPT)
        call = {"name": RUN_ACTION, "proposal_id": result["proposal_id"]}
        finish_turn(
            turn.reply,
            text="It is ready.",
            status="completed",
            token_usage=None,
            tool_calls=[call],
        )
        self.assertIn("waiting for the user", ask(self.user, "And?").cards[0])
        self.press(result["proposal_id"])
        prompt = Prompt.active_objects.get(user=self.user)
        card = ask(self.user, "Rename it").cards[0]
        self.assertIn("Create the prompt “Lab tutor”: applied", card)
        self.assertIn(f'"id": {prompt.pk}', card)

    def test_a_plan_of_changes_cannot_smuggle_in_an_action(self):
        _, errors = parse_change_plan(
            {"actions": [{"type": ProposalActionType.RUN_ACTION, "name": "x"}]}
        )
        self.assertIn("unknown type", errors[0])
