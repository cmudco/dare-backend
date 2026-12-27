"""Pure rules: the window, the open routes and what a chat turn keeps."""

from datetime import datetime, timedelta, timezone

from django.test import SimpleTestCase

from assessments.constants import AssessmentFeature, AssessmentPhase, TurnRefusal
from assessments.domain.flags import restrict_flags
from assessments.domain.routes import is_route_open
from assessments.domain.turn import restrict_turn, turn_refusal
from assessments.domain.window import phase_at

START = datetime(2026, 12, 10, 14, 0, tzinfo=timezone.utc)
END = START + timedelta(minutes=90)
NOTHING_EXTRA = frozenset()


class PhaseTests(SimpleTestCase):
    def test_window_includes_its_start_and_excludes_its_end(self):
        second = timedelta(seconds=1)
        self.assertEqual(phase_at(START, END, START - second), AssessmentPhase.UPCOMING)
        self.assertEqual(phase_at(START, END, START), AssessmentPhase.RUNNING)
        self.assertEqual(phase_at(START, END, END - second), AssessmentPhase.RUNNING)
        self.assertEqual(phase_at(START, END, END), AssessmentPhase.ENDED)


class RouteTests(SimpleTestCase):
    def test_chat_routes_are_open(self):
        for path in (
            "/api/conversations/",
            "/api/conversations/ABC123/",
            "/api/conversations/ABC123/messages/",
            "/api/messages/41/soft-delete/",
            "/api/llms/",
            "/api/assessments/mine/",
            "/users/api/dj-rest-auth/user/",
        ):
            self.assertTrue(is_route_open(path, NOTHING_EXTRA), path)

    def test_everything_else_is_closed(self):
        for path in (
            "/api/projects/",
            "/api/files/",
            "/api/prompts/",
            "/api/memory/items/",
            "/api/research/projects/",
            "/api/conversations/bulk-delete/",
            "/api/conversations/ABC123/fork/",
            "/api/conversations/ABC123/export-pdf/",
            "/api/billing/wallets/litellm/",
            "/api/user-api-keys/",
            "/api/some-route-added-next-year/",
        ):
            self.assertFalse(is_route_open(path, NOTHING_EXTRA), path)

    def test_artifact_routes_open_only_when_artifacts_are_allowed(self):
        allowed = frozenset({AssessmentFeature.ARTIFACTS})
        for path in (
            "/api/artifacts/7/content/",
            "/api/conversations/ABC123/artifacts/",
            "/api/skills/",
        ):
            self.assertFalse(is_route_open(path, NOTHING_EXTRA), path)
            self.assertTrue(is_route_open(path, allowed), path)


class FlagTests(SimpleTestCase):
    FLAGS = {
        "enable_rag": True,
        "enable_artifacts": True,
        "enable_image_generation": False,
        "enable_litellm_wallet": True,
    }

    def test_locked_features_are_switched_off(self):
        flags = restrict_flags(self.FLAGS, frozenset())

        self.assertFalse(flags["enable_rag"])
        self.assertFalse(flags["enable_artifacts"])
        self.assertTrue(flags["enable_litellm_wallet"])

    def test_allowed_feature_keeps_its_flag(self):
        flags = restrict_flags(self.FLAGS, {AssessmentFeature.ARTIFACTS})

        self.assertTrue(flags["enable_artifacts"])

    def test_allowing_a_feature_never_switches_its_flag_on(self):
        flags = restrict_flags(self.FLAGS, {AssessmentFeature.IMAGE_GENERATION})

        self.assertFalse(flags["enable_image_generation"])

    def test_every_flag_is_reported(self):
        self.assertEqual(set(restrict_flags(self.FLAGS, frozenset())), set(self.FLAGS))


class TurnRefusalTests(SimpleTestCase):
    def test_ordinary_chat_outside_any_assessment_runs(self):
        self.assertIsNone(turn_refusal(None, None))

    def test_chat_of_the_running_assessment_runs(self):
        self.assertIsNone(turn_refusal(3, 3))

    def test_other_chats_are_locked_while_an_assessment_runs(self):
        self.assertEqual(turn_refusal(None, 3), TurnRefusal.LOCKED)
        self.assertEqual(turn_refusal(2, 3), TurnRefusal.LOCKED)

    def test_assessment_chat_is_closed_once_nothing_runs(self):
        self.assertEqual(turn_refusal(3, None), TurnRefusal.ENDED)


class RestrictTurnTests(SimpleTestCase):
    def payload(self):
        return {
            "message": "Explain the ruling",
            "model_id": "12",
            "images": [],
            "prompt_id": 9,
            "file_ids": [4],
            "embedding_ids": [4],
            "use_memory": True,
            "mcp_server_ids": [2],
            "dare_tool_slugs": ["search_documents"],
            "ensemble": object(),
            "code_sandbox_enabled": True,
            "web_search_enabled": True,
            "web_fetch_enabled": True,
            "artifacts_enabled": True,
            "skill": "page",
            "image_generation_enabled": True,
            "a_field_added_next_year": True,
        }

    def test_plain_chat_keeps_only_the_message_and_model(self):
        payload = self.payload()

        restrict_turn(payload, master_prompt="Guide.", allowed_features=NOTHING_EXTRA)

        self.assertEqual(
            payload,
            {
                "message": "Explain the ruling",
                "model_id": "12",
                "images": [],
                "system_prompt": "Guide.",
            },
        )

    def test_an_allowed_feature_keeps_its_own_switches(self):
        payload = self.payload()

        restrict_turn(
            payload,
            master_prompt="",
            allowed_features=frozenset({AssessmentFeature.WEB_SEARCH}),
        )

        self.assertTrue(payload["web_search_enabled"])
        self.assertTrue(payload["web_fetch_enabled"])
        self.assertNotIn("artifacts_enabled", payload)
        self.assertNotIn("skill", payload)
        self.assertNotIn("image_generation_enabled", payload)

    def test_a_picked_skill_belongs_to_the_artifacts_feature(self):
        payload = self.payload()

        restrict_turn(
            payload,
            master_prompt="",
            allowed_features=frozenset({AssessmentFeature.ARTIFACTS}),
        )

        self.assertTrue(payload["artifacts_enabled"])
        self.assertEqual(payload["skill"], "page")

    def test_an_empty_master_prompt_still_replaces_the_students_prompt(self):
        payload = self.payload()

        restrict_turn(payload, master_prompt="", allowed_features=NOTHING_EXTRA)

        self.assertEqual(payload["system_prompt"], "")
        self.assertNotIn("prompt_id", payload)
