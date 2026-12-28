"""Boundary and policy decisions behind a panel/council turn."""

from importlib import import_module
from types import SimpleNamespace

from asgiref.sync import async_to_sync
from django.apps import apps
from django.test import SimpleTestCase, TestCase
from rest_framework.test import APIClient

from conversations.models import Conversation, Message
from conversations.services.ensemble_service import (
    EnsembleError,
    EnsembleTurn,
    EnsembleTurnService,
    _parse_evaluation,
    ensemble_enabled_for,
    ensemble_participants,
)
from core.services.dtos.builder import ARTIFACT_TOOL_SLUGS
from core.services.dtos.ensemble_dto import MAX_RESPONDERS, EnsembleRequest
from feature_flags.models import FeatureFlag, UserFeatureOverride
from users.models import User

ensemble_flag = import_module("feature_flags.migrations.0007_seed_ensemble_flag")
seat_backfill = import_module(
    "conversations.migrations.0121_backfill_deliberation_seats"
)


class EnsembleRequestTests(SimpleTestCase):
    def test_parses_a_valid_panel(self):
        request = EnsembleRequest.parse(
            {"depth": "panel", "responder_ids": [29, "31"], "chairman_id": 29}
        )
        self.assertEqual(request.depth, "panel")
        self.assertEqual(request.responder_ids, ("29", "31"))
        self.assertEqual(request.chairman_id, "29")

    def test_rejects_single_model_and_unknown_depth(self):
        self.assertIsNone(EnsembleRequest.parse(None))
        self.assertIsNone(
            EnsembleRequest.parse(
                {"depth": "panel", "responder_ids": [29], "chairman_id": 29}
            )
        )
        self.assertIsNone(
            EnsembleRequest.parse(
                {"depth": "jury", "responder_ids": [29, 31], "chairman_id": 29}
            )
        )


class RolePolicyTests(SimpleTestCase):
    def _turn(self):
        return EnsembleTurn(
            message_data={
                "message": "q",
                "ensemble": object(),
                "artifacts_enabled": True,
                "web_search_enabled": True,
                "mcp_server_ids": [7],
                "dare_tool_slugs": ["create_chart", "search_documents"],
                "use_memory": True,
            },
            user_message="q",
            conversation=None,
            user=None,
            platform=None,
        )

    def test_responders_keep_tools_but_never_create_artifacts(self):
        data = self._turn().message_data_for("responder-1")
        self.assertFalse(data["artifacts_enabled"])
        self.assertTrue(data["web_search_enabled"])
        self.assertEqual(data["dare_tool_slugs"], ["search_documents"])
        self.assertNotIn("ensemble", data)

    def test_evaluators_judge_on_shared_evidence_only(self):
        data = self._turn().message_data_for("evaluator-2")
        self.assertFalse(data["web_search_enabled"])
        self.assertEqual(data["mcp_server_ids"], [])
        self.assertEqual(data["dare_tool_slugs"], [])
        self.assertFalse(data["use_memory"])

    def test_chairman_owns_artifacts_and_nothing_else(self):
        data = self._turn().message_data_for("chairman")
        self.assertTrue(data["artifacts_enabled"])
        self.assertFalse(data["web_search_enabled"])
        self.assertEqual(data["mcp_server_ids"], [])
        self.assertTrue(set(data["dare_tool_slugs"]) <= ARTIFACT_TOOL_SLUGS)


class EvaluationParsingTests(SimpleTestCase):
    def test_reads_json_with_or_without_a_fence(self):
        ranking, notes = _parse_evaluation(
            '```json\n{"ranking": ["B", "A"], "notes": "B cites sources."}\n```'
        )
        self.assertEqual(ranking, ["B", "A"])
        self.assertEqual(notes, "B cites sources.")

    def test_prose_falls_back_to_no_ranking(self):
        ranking, notes = _parse_evaluation("I prefer the second draft.")
        self.assertEqual(ranking, [])
        self.assertEqual(notes, "I prefer the second draft.")


class EnsembleFlagGateTests(TestCase):
    """Panel/council turns are allowed only when the user's flag is on."""

    def setUp(self):
        self.user = User.objects.create_user(
            email="ensemble-gate@example.com", password="password"
        )
        ensemble_flag.seed(apps, None)
        self.flag = FeatureFlag.objects.get(key=ensemble_flag.KEY)

    def test_off_by_default(self):
        self.assertFalse(ensemble_enabled_for(self.user))
        self.assertFalse(ensemble_enabled_for(None))

    def test_on_with_a_user_override(self):
        UserFeatureOverride.objects.create(flag=self.flag, user=self.user, enabled=True)
        self.assertTrue(ensemble_enabled_for(self.user))


class EnsembleBriefTests(SimpleTestCase):
    def _request(self, briefs):
        return EnsembleRequest.parse(
            {
                "depth": "panel",
                "responder_ids": [29, 31, 34],
                "chairman_id": 29,
                "briefs": briefs,
            }
        )

    def test_angles_align_with_the_line_up_and_blank_briefs_mean_default(self):
        request = self._request(
            {"responder": "  ", "chairman": "Fuse it.", "angles": ["Skeptic"]}
        )
        self.assertIsNone(request.briefs.responder)
        self.assertEqual(request.briefs.chairman, "Fuse it.")
        self.assertEqual(request.briefs.angles, ("Skeptic", "", ""))
        self.assertTrue(request.briefs.is_custom)
        self.assertFalse(self._request(None).briefs.is_custom)

    def test_seat_angle_is_appended_to_the_brief_that_applies(self):
        turn = EnsembleTurn(
            message_data={"message": "q"},
            user_message="q",
            conversation=None,
            user=None,
            platform=None,
            briefs=self._request(
                {"responder": "Be brief.", "angles": ["", "Lead with data"]}
            ).briefs,
        )
        self.assertEqual(turn.instructions_for("responder-1", "LIB"), "Be brief.")
        seat_two = turn.instructions_for("responder-2", "LIB")
        self.assertTrue(seat_two.startswith("Be brief.\n\n"))
        self.assertIn("Lead with data", seat_two)
        self.assertEqual(turn.instructions_for("chairman", "LIB"), "LIB")
        self.assertNotIn("Lead with data", turn.instructions_for("evaluator-2", "LIB"))


class RepeatedSeatTests(SimpleTestCase):
    def test_each_seat_of_a_repeated_model_has_its_own_number_and_label(self):
        gpt = SimpleNamespace(id=5, name="GPT", provider="openai")
        claude = SimpleNamespace(id=7, name="Claude", provider="anthropic")
        briefs = EnsembleRequest.parse(
            {
                "depth": "council",
                "responder_ids": [5, 5, 7],
                "chairman_id": 7,
                "briefs": {"angles": ["", "Skeptic"]},
            }
        ).briefs

        participants = ensemble_participants(
            "council", [gpt, gpt, claude], claude, briefs
        )
        snapshots = {p.node_id: p.snapshot(None) for p in participants}

        self.assertEqual(
            [snapshots[f"responder-{i}"]["seat"] for i in (1, 2, 3)], [1, 2, 3]
        )
        self.assertEqual(snapshots["responder-2"]["label"], "GPT · 2")
        self.assertEqual(snapshots["responder-2"]["modelId"], "5")
        self.assertEqual(snapshots["responder-2"]["angle"], "Skeptic")
        self.assertEqual(snapshots["evaluator-1"]["label"], "GPT · 1")
        self.assertIsNone(snapshots["chairman"]["seat"])
        self.assertEqual(snapshots["chairman"]["label"], "Claude")


class SeatCapTests(SimpleTestCase):
    def test_a_line_up_over_the_seat_cap_is_refused_before_any_model_runs(self):
        ensemble = EnsembleRequest.parse(
            {
                "depth": "council",
                "responder_ids": [5] * (MAX_RESPONDERS + 1),
                "chairman_id": 5,
            }
        )
        service = EnsembleTurnService(send=None, resolve_descriptor=None)

        with self.assertRaisesMessage(EnsembleError, f"at most {MAX_RESPONDERS}"):
            async_to_sync(service.run)(
                ensemble=ensemble,
                message_data={},
                message_obj=None,
                conversation=None,
                user=object(),
                platform=None,
            )


class SavedDeliberationBackfillTests(TestCase):
    def test_saved_deliberations_get_the_seats_a_live_one_sends(self):
        user = User.objects.create_user(
            email="ensemble-backfill@example.com", password="password"
        )
        conversation = Conversation.active_objects.create(user=user)
        saved = Message.active_objects.create(
            conversation=conversation,
            sender_type=2,
            deliberation={
                "responders": [
                    {"modelName": "GPT"},
                    {"modelName": "Claude"},
                    {"modelName": "GPT"},
                ],
                "chairman": {"modelName": "Claude"},
            },
        )
        live = {
            "responders": [{"seat": 1, "label": "GPT", "modelName": "GPT"}],
            "chairman": {"seat": None, "label": "Chair", "modelName": "GPT"},
        }
        current = Message.active_objects.create(
            conversation=conversation, sender_type=2, deliberation=live
        )

        seat_backfill.backfill(apps, None)

        saved.refresh_from_db()
        responders = saved.deliberation["responders"]
        self.assertEqual(
            [(r["seat"], r["label"]) for r in responders],
            [(1, "GPT · 1"), (2, "Claude"), (3, "GPT · 2")],
        )
        self.assertIsNone(saved.deliberation["chairman"]["seat"])
        self.assertEqual(saved.deliberation["chairman"]["label"], "Claude")
        current.refresh_from_db()
        self.assertEqual(current.deliberation, live)


class EnsemblePresetApiTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(email="briefs@example.com", password="x")
        self.client = APIClient()
        self.client.force_authenticate(self.user)

    def test_defaults_come_from_the_role_prompts(self):
        self.assertEqual(
            APIClient().get("/api/ensemble-presets/defaults/").status_code, 401
        )
        response = self.client.get("/api/ensemble-presets/defaults/")
        self.assertEqual(response.status_code, 200)
        self.assertIn("panel", response.json()["responder"])
        self.assertIn("chairman", response.json()["chairman"])

    def test_presets_are_private_to_their_owner(self):
        created = self.client.post(
            "/api/ensemble-presets/",
            {"name": "Debate", "angles": ["For", "Against"]},
            format="json",
        )
        self.assertEqual(created.status_code, 201, created.content)
        other = User.objects.create_user(email="other@example.com", password="x")
        self.client.force_authenticate(other)
        self.assertEqual(
            self.client.get("/api/ensemble-presets/").json()["results"], []
        )
