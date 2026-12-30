"""Ask DARE using the DARE MCP: every change is a card the user agrees to."""

from unittest.mock import patch

from assistant.constants import PROPOSE_CHANGES, ProposalStatus
from assistant.models import AssistantProposal
from assistant.services.account_tools import execute_account_tool
from assistant.services.thread_service import finish_turn
from assistant.tests.test_assistant import AssistantTestCase, ask
from conversations.models import Conversation
from feature_flags.models import FeatureFlag
from files.constants import FileStatus
from files.models import File, Folder
from knowledge_graph.models import KnowledgeGraph
from mcp.services import dare_actions
from projects.models import PersonalProject
from prompts.models import Prompt

PROMPT = {"title": "Lab tutor", "content": "You help with lab reports."}


class ActionTestCase(AssistantTestCase):
    def setUp(self):
        super().setUp()
        FeatureFlag.objects.update(default_enabled=True)

    def run_action(self, name, inputs):
        arguments = {"name": name, "inputs": inputs}
        return execute_account_tool("run_action", arguments, self.user)

    def press(self, proposal_id, command="apply", **body):
        url = f"/api/assistant/proposals/{proposal_id}/{command}/"
        return self.client.post(url, body, format="json").json()

    def end_turn(self, *cards):
        """The reply of a turn in which the model made these cards."""
        return finish_turn(
            ask(self.user, "Sort my files").reply,
            text="Ready.",
            status="completed",
            token_usage=None,
            tool_calls=[{"proposal_id": card["proposal_id"]} for card in cards],
        )


class CardTests(ActionTestCase):
    def test_a_change_is_a_card_and_happens_only_when_it_is_pressed(self):
        result = self.run_action("create_prompt", PROMPT)
        self.assertEqual(result["waits_for_button"], "Create prompt")
        self.assertFalse(Prompt.active_objects.filter(user=self.user).exists())
        card = self.press(result["proposal_id"])
        self.assertEqual(card["status"], ProposalStatus.APPLIED)
        self.assertEqual(card["actions"][0]["run"]["page"], "/templates/prompts")
        prompt = Prompt.active_objects.get(user=self.user)
        self.assertEqual(prompt.content, PROMPT["content"])

    def test_looking_something_up_answers_at_once(self):
        self.assertTrue(self.run_action("list_tags", {})["success"])
        self.assertFalse(AssistantProposal.active_objects.exists())

    def test_pressing_twice_runs_it_once(self):
        proposal_id = self.run_action("create_prompt", PROMPT)["proposal_id"]
        self.press(proposal_id)
        self.press(proposal_id)
        self.assertEqual(Prompt.active_objects.filter(user=self.user).count(), 1)

    def test_a_change_can_be_taken_back(self):
        prompt = Prompt.active_objects.create(user=self.user, title="Old", content="A")
        inputs = {"prompt_id": prompt.pk, "title": "New"}
        proposal_id = self.run_action("edit_prompt", inputs)["proposal_id"]
        self.press(proposal_id)
        prompt.refresh_from_db()
        self.assertEqual(prompt.title, "New")
        self.press(proposal_id, "undo")
        prompt.refresh_from_db()
        self.assertEqual((prompt.title, prompt.content), ("Old", "A"))

    def test_a_card_says_what_it_costs_and_who_sees_it(self):
        chat = Conversation.active_objects.create(
            user=self.user, title="Open", is_published=True
        )
        graph = KnowledgeGraph.objects.create(user=self.user, name="G")
        with patch.object(dare_actions, "price_now", return_value=0.42):
            self.run_action("suggest_graph_relationships", {"graph_id": graph.pk})
        self.run_action(
            "change_chat", {"conversation_id": chat.conversation_id, "title": "New"}
        )
        paid, seen = (
            card.plan["actions"][0]["run"]
            for card in AssistantProposal.active_objects.order_by("id")
        )
        self.assertEqual((paid["price_usd"], paid["seen_by_others"]), (0.42, False))
        self.assertEqual((seen["price_usd"], seen["seen_by_others"]), (None, True))

    def test_a_mistake_of_the_model_never_reaches_the_user(self):
        for name, inputs in (
            ("create_prompt", {"title": "No text"}),
            ("read_prompt", {"prompt_id": 424242}),
            ("purge_files", {"file_ids": [1]}),
            ("create_graph", {"name": "Empty", "file_ids": []}),
        ):
            with self.subTest(name):
                result = self.run_action(name, inputs)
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
            # A tab that still shows the first price has not agreed to the second.
            stale = self.press(proposal_id, priceUsd=0.10)
            self.assertEqual(stale["status"], ProposalStatus.PENDING)
            self.assertEqual(self.press(proposal_id)["status"], ProposalStatus.APPLIED)

    def test_a_refused_undo_says_why_and_stays_done(self):
        prompt = Prompt.active_objects.create(user=self.user, title="Old", content="A")
        inputs = {"prompt_id": prompt.pk, "title": "New"}
        result = self.run_action("edit_prompt", inputs)
        self.press(result["proposal_id"])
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
        call = {"name": "run_action", "proposal_id": result["proposal_id"]}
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

    def test_a_card_the_model_made_again_replaces_the_earlier_one(self):
        def plan(name):
            actions = [{"type": "add_to_folder", "name": name}]
            return execute_account_tool(
                PROPOSE_CHANGES, {"summary": name, "actions": actions}, self.user
            )

        made = [
            plan("Draft"),
            self.run_action("create_prompt", PROMPT),
            self.run_action("create_prompt", {**PROMPT, "title": "B"}),
            self.run_action("create_prompt", PROMPT),
            plan("Final"),
        ]
        shown = self.end_turn(*made).proposals.order_by("pk")
        self.assertEqual(
            [card.pk for card in shown], [card["proposal_id"] for card in made[2:]]
        )

    def test_the_same_change_to_two_things_makes_two_cards(self):
        chats = [
            Conversation.active_objects.create(user=self.user, title="New Chat")
            for _ in range(2)
        ]
        made = [
            self.run_action(
                "change_chat", {"conversation_id": chat.conversation_id, "title": "A"}
            )
            for chat in chats
        ]
        for chat in chats:
            inputs = {"object_id": chat.conversation_id, "emails": ["a@example.com"]}
            made.append(self.run_action("share_chat", inputs))
        self.assertEqual(self.end_turn(*made).proposals.count(), 4)

    def test_a_card_says_what_is_passed_on(self):
        project = PersonalProject.objects.create(user=self.user, name="Lab")
        inputs = {"project_id": project.pk, "is_published": True}
        made = self.run_action("publish_project", inputs)
        card = AssistantProposal.objects.get(pk=made["proposal_id"])
        self.assertIn("files, instructions", card.plan["actions"][0]["notice"])

    def test_a_folder_can_be_made_without_files(self):
        plan = {"summary": "F", "actions": [{"type": "add_to_folder", "name": "New"}]}
        result = execute_account_tool(PROPOSE_CHANGES, plan, self.user)
        self.press(result["proposal_id"])
        folders = Folder.objects.filter(user=self.user, name="New")
        self.assertTrue(folders.exists())
        self.press(result["proposal_id"], "undo")
        self.assertFalse(folders.exists())
