"""The graph behind a panel or council turn."""

from django.test import SimpleTestCase, TestCase

from conversations.models import LLM
from users.models import User
from workflows.models import StartNodeData
from workflows.services.ensemble_workflow_builder import (
    DEPTH_COUNCIL,
    get_or_create_ensemble_workflow,
    line_up_title,
    seat_labels,
)


class SeatLabelTests(SimpleTestCase):
    def test_a_line_up_without_repeats_keeps_model_names(self):
        self.assertEqual(seat_labels(["GPT", "Claude"]), ["GPT", "Claude"])

    def test_a_repeated_model_is_numbered_per_seat(self):
        self.assertEqual(
            seat_labels(["GPT", "Claude", "GPT", "GPT"]),
            ["GPT · 1", "Claude", "GPT · 2", "GPT · 3"],
        )


class LineUpTitleTests(SimpleTestCase):
    def test_repeated_seats_are_counted_not_listed(self):
        self.assertEqual(
            line_up_title("council", ["GPT", "Claude", "GPT", "GPT"]),
            "Council · GPT ×3, Claude",
        )

    def test_a_long_line_up_fits_the_title_column(self):
        limit = StartNodeData._meta.get_field("title").max_length
        names = [f"Model with a long catalog name {i}" for i in range(12)]

        title = line_up_title("panel", names)

        self.assertEqual(len(title), limit)
        self.assertTrue(title.endswith("…"))


class RepeatedModelGraphTests(TestCase):
    def test_reviewers_and_chairman_can_tell_repeated_seats_apart(self):
        user = User.objects.create_user(
            email="ensemble-seats@example.com", password="password"
        )
        gpt = LLM.objects.create(name="GPT", identifier="gpt", provider="openai")
        claude = LLM.objects.create(
            name="Claude", identifier="claude", provider="anthropic"
        )

        workflow = get_or_create_ensemble_workflow(
            user, DEPTH_COUNCIL, [gpt, gpt, claude], claude
        )

        labels = {
            node.node_id: node.data_object.label
            for node in workflow.nodes.all()
            if node.node_type == "step"
        }
        self.assertEqual(labels["responder-1"], "GPT · 1")
        self.assertEqual(labels["responder-2"], "GPT · 2")
        self.assertEqual(labels["responder-3"], "Claude")
        self.assertEqual(labels["evaluator-2"], "GPT · 2 · review")
