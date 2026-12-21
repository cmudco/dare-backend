"""What a running assessment closes, scopes and rewrites for its student."""

import json
from datetime import timedelta
from decimal import Decimal
from unittest.mock import AsyncMock, patch

from asgiref.sync import async_to_sync
from django.utils import timezone

from assessments.constants import ASSESSMENT_LOCKED_CODE, AssessmentFeature, TurnRefusal
from assessments.services.lock import gate_turn
from assessments.tests.base import AssessmentSocketTestCase, AssessmentTestCase
from billing.constants import (
    LITELLM_SPEND_LIMIT_REACHED,
    LiteLLMKeySourceChoice,
    UserWalletPreferenceTypeChoice,
)
from billing.exceptions import PaymentRequiredError
from billing.models import GroupWallet, LiteLLMKey, LiteLLMSpend, UserWalletPreference
from conversations.constants import ArtifactType
from conversations.models import LLM, Conversation, Message, ModelGroup
from conversations.namespaces.chat import ChatNamespace
from conversations.services.artifact_service import create_artifact_sync
from conversations.services.message_coordinator import MessageCoordinator
from conversations.services.message_helpers.db_helpers import _resolve_litellm_ref
from core.services.api_key_service import get_dispatch_credentials_for_user_sync
from feature_flags.models import FeatureFlag

CONVERSATIONS_URL = "/api/conversations/"


class RequestLockTests(AssessmentTestCase):
    def test_locked_student_is_refused_a_closed_route(self):
        self.make_assessment()

        response = self.client_for(self.member).get("/api/projects/")

        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.json()["code"], ASSESSMENT_LOCKED_CODE)

    def test_locked_student_still_reaches_chat(self):
        self.make_assessment()

        response = self.client_for(self.member).get(CONVERSATIONS_URL)

        self.assertEqual(response.status_code, 200)

    def test_other_users_are_not_affected(self):
        self.make_assessment()

        response = self.client_for(self.outsider).get("/api/projects/")

        self.assertEqual(response.status_code, 200)

    def test_route_reopens_when_the_window_ends(self):
        self.make_assessment(starts_in=-120, lasts=60)

        response = self.client_for(self.member).get("/api/projects/")

        self.assertEqual(response.status_code, 200)

    def test_request_without_a_token_is_left_to_the_view(self):
        self.make_assessment()

        response = self.client.get("/api/projects/")

        self.assertEqual(response.status_code, 401)

    def test_artifact_routes_follow_the_assessments_settings(self):
        assessment = self.make_assessment()
        chat = self.make_chat(self.member, assessment)
        url = f"{CONVERSATIONS_URL}{chat.conversation_id}/artifacts/"
        client = self.client_for(self.member)

        self.assertEqual(client.get(url).status_code, 403)

        assessment.allowed_features = [AssessmentFeature.ARTIFACTS]
        assessment.save(update_fields=["allowed_features"])
        self.assertEqual(client.get(url).status_code, 200)


class FeatureFlagTests(AssessmentTestCase):
    FLAGS_URL = "/api/feature-flags/me/"

    def setUp(self):
        super().setUp()
        for key in ("enable_rag", "enable_artifacts"):
            FeatureFlag.objects.update_or_create(
                key=key, defaults={"default_enabled": True}
            )

    def test_running_assessment_switches_locked_features_off(self):
        self.make_assessment(allowed_features=[AssessmentFeature.ARTIFACTS])

        flags = self.client_for(self.member).get(self.FLAGS_URL).json()["flags"]

        self.assertFalse(flags["enableRag"])
        self.assertTrue(flags["enableArtifacts"])

    def test_flags_are_untouched_outside_an_assessment(self):
        self.make_assessment()

        flags = self.client_for(self.outsider).get(self.FLAGS_URL).json()["flags"]

        self.assertTrue(flags["enableRag"])


class ConversationScopeTests(AssessmentTestCase):
    def test_chat_started_during_the_window_joins_the_assessment(self):
        assessment = self.make_assessment()

        response = self.client_for(self.member).post(
            CONVERSATIONS_URL, {"title": "Question 1"}, format="json"
        )

        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.data["assessment"], assessment.pk)

    def test_chat_started_outside_a_window_joins_nothing(self):
        self.make_assessment(starts_in=30)

        response = self.client_for(self.member).post(
            CONVERSATIONS_URL, {"title": "Notes"}, format="json"
        )

        self.assertIsNone(response.data["assessment"])

    def test_client_cannot_move_a_chat_out_of_its_assessment(self):
        assessment = self.make_assessment()
        chat = self.make_chat(self.member, assessment)

        self.client_for(self.member).patch(
            f"{CONVERSATIONS_URL}{chat.conversation_id}/",
            {"assessment": None, "title": "Renamed"},
            format="json",
        )

        chat.refresh_from_db()
        self.assertEqual(chat.assessment, assessment)
        self.assertEqual(chat.title, "Renamed")

    def test_old_chats_are_out_of_reach_during_the_window(self):
        old = self.make_chat(self.member, None, "My earlier answer", title="Old")
        assessment = self.make_assessment()
        current = self.make_chat(self.member, assessment, title="Question 1")
        client = self.client_for(self.member)

        listed = client.get(CONVERSATIONS_URL).data["results"]
        self.assertEqual(
            [chat["conversation_id"] for chat in listed], [current.conversation_id]
        )
        old_url = f"{CONVERSATIONS_URL}{old.conversation_id}/"
        self.assertEqual(client.get(old_url).status_code, 404)
        self.assertEqual(client.get(f"{old_url}messages/").status_code, 404)
        message = old.messages.get()
        self.assertEqual(client.get(f"/api/messages/{message.pk}/").status_code, 404)

    def test_every_chat_is_back_after_the_window(self):
        assessment = self.make_assessment(starts_in=-120, lasts=60)
        old = self.make_chat(self.member, None, title="Old")
        exam = self.make_chat(self.member, assessment, title="Question 1")

        listed = self.client_for(self.member).get(CONVERSATIONS_URL).data["results"]

        self.assertCountEqual(
            [chat["conversation_id"] for chat in listed],
            [old.conversation_id, exam.conversation_id],
        )

    def test_artifacts_of_old_chats_are_out_of_reach_during_the_window(self):
        assessment = self.make_assessment(
            allowed_features=[AssessmentFeature.ARTIFACTS]
        )
        client = self.client_for(self.member)

        for chat, expected in (
            (self.make_chat(self.member, title="Old"), 404),
            (self.make_chat(self.member, assessment, title="Question 1"), 200),
        ):
            artifact = create_artifact_sync(
                conversation=chat,
                message=None,
                title="Trail map",
                content="Yosemite Falls",
                artifact_type=ArtifactType.DOCUMENT,
                filename="trail-map.md",
                content_type="text/markdown",
                source_tool="create_docx",
            )
            with self.subTest(chat=chat.title):
                response = client.patch(
                    f"/api/artifacts/{artifact.pk}/content/",
                    {"content": "Bridalveil Fall"},
                    format="json",
                )
                self.assertEqual(response.status_code, expected)


class ChatSocketTests(AssessmentSocketTestCase):
    """The chat socket follows the same window as the REST history."""

    def subscribe(self, chat):
        namespace = ChatNamespace()
        session = {"user": self.member, "subscriptions": set(), "platform": "DARE"}
        namespace.sessions["sid"] = session
        chat_module = "conversations.namespaces.chat"
        with (
            patch(f"{chat_module}.sio", AsyncMock()),
            patch(f"{chat_module}.MessageCoordinator", return_value=AsyncMock()),
        ):
            answer = async_to_sync(namespace.on_subscribe_conversation)(
                "sid", {"conversationId": chat.conversation_id}
            )
        return answer.get("success", False), session["subscriptions"]

    def test_only_the_assessments_chats_open_during_the_window(self):
        old = self.make_chat(self.member, title="Old")
        assessment = self.make_assessment()
        current = self.make_chat(self.member, assessment, title="Question 1")

        self.assertEqual(self.subscribe(old), (False, set()))
        self.assertEqual(self.subscribe(current), (True, {current.conversation_id}))

        assessment.ends_at = timezone.now() - timedelta(minutes=1)
        assessment.save(update_fields=["ends_at"])
        self.assertEqual(self.subscribe(old), (True, {old.conversation_id}))

    def test_a_chat_opened_before_the_window_takes_no_turns_during_it(self):
        old = self.make_chat(self.member, title="Old")
        send = AsyncMock()
        coordinator = MessageCoordinator(
            conversation=old, user=self.member, send_callback=send
        )
        self.make_assessment()

        async_to_sync(coordinator.handle_new_message)({"message": "Recap my notes"})

        send.assert_awaited_once()
        sent = json.loads(send.await_args.args[0])
        self.assertEqual(sent["errorCode"], TurnRefusal.LOCKED)
        self.assertFalse(old.messages.exists())


class ModelCatalogTests(AssessmentTestCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.allowed = LLM.objects.create(
            name="Allowed", identifier="allowed-model", provider="openai"
        )
        cls.other = LLM.objects.create(
            name="Other", identifier="other-model", provider="openai"
        )
        model_group = ModelGroup.objects.create(name="Exam models")
        model_group.allowed_models.add(cls.allowed)
        cls.group.model_group = model_group
        cls.group.save(update_fields=["model_group"])

    def test_enrolled_student_gets_the_assessment_groups_models(self):
        assessment = self.make_assessment()
        self.enroll(assessment, self.outsider)

        self.assertEqual(list(LLM.visible_for_user(self.outsider)), [self.allowed])

    def test_same_student_has_the_full_catalog_before_the_window(self):
        assessment = self.make_assessment(starts_in=30)
        self.enroll(assessment, self.outsider)

        self.assertIn(self.other, LLM.visible_for_user(self.outsider))

    def test_only_the_assessment_groups_gateway_key_routes_a_chat(self):
        personal = LiteLLMKey.objects.create(
            source=LiteLLMKeySourceChoice.USER,
            owner_user=self.member,
            created_by=self.member,
            label="Mine",
            base_url="https://gateway.example.com",
            api_key="sk-personal",
        )
        cohort = LiteLLMKey.objects.create(
            source=LiteLLMKeySourceChoice.ADMIN_GROUP,
            source_group=self.group,
            created_by=self.owner,
            label="Course",
            base_url="https://gateway.example.com",
            api_key="sk-course",
        )
        self.assertIsNotNone(_resolve_litellm_ref(personal.pk, "m", self.member))

        self.make_assessment()

        self.assertIsNone(_resolve_litellm_ref(personal.pk, "m", self.member))
        self.assertIsNotNone(_resolve_litellm_ref(cohort.pk, "m", self.member))


class GuestGatewayKeyTests(AssessmentTestCase):
    """A student who joined by code runs the assessment on its group's gateway key."""

    def setUp(self):
        FeatureFlag.objects.update_or_create(
            key="enable_litellm_wallet", defaults={"default_enabled": True}
        )
        GroupWallet.objects.create(group=self.group, litellm_member_cap=Decimal("15"))
        self.key = LiteLLMKey.objects.create(
            source=LiteLLMKeySourceChoice.ADMIN_GROUP,
            source_group=self.group,
            created_by=self.owner,
            label="Course",
            base_url="https://gateway.example.com",
            api_key="sk-course",
        )
        self.assessment = self.make_assessment()
        self.enroll(self.assessment, self.outsider)

    def spend(self, amount):
        LiteLLMSpend.objects.create(
            user=self.outsider,
            litellm_key=self.key,
            total_reference_amount=Decimal(amount),
            call_count=1,
        )

    def test_key_is_theirs_only_while_the_assessment_runs(self):
        self.assertIsNotNone(_resolve_litellm_ref(self.key.pk, "m", self.outsider))

        self.assessment.ends_at = timezone.now() - timedelta(minutes=1)
        self.assessment.save(update_fields=["ends_at"])

        self.assertIsNone(_resolve_litellm_ref(self.key.pk, "m", self.outsider))

    def test_wallet_list_offers_the_key_with_the_groups_allowance(self):
        self.spend("4")

        wallets = self.client_for(self.outsider).get("/api/billing/wallets/").json()
        row = next(w for w in wallets["wallets"] if w.get("refId") == str(self.key.pk))

        self.assertEqual(Decimal(row["status"]["spendLimit"]["limit"]), Decimal("15"))
        self.assertEqual(Decimal(row["status"]["spendLimit"]["used"]), Decimal("4"))

    def test_guest_is_refused_once_the_groups_allowance_is_used(self):
        pref = UserWalletPreference.get_or_create_for(self.outsider)
        pref.active_wallet_type = UserWalletPreferenceTypeChoice.LITELLM
        pref.active_wallet_ref_id = str(self.key.pk)
        pref.save()
        self.spend("15")

        with self.assertRaises(PaymentRequiredError) as caught:
            get_dispatch_credentials_for_user_sync("custom", self.outsider)

        self.assertEqual(caught.exception.code, LITELLM_SPEND_LIMIT_REACHED)


class TurnGateTests(AssessmentTestCase):
    def payload(self):
        return {"message": "Explain the ruling", "prompt_id": 9, "use_memory": True}

    def test_turn_in_an_assessment_chat_runs_under_the_master_prompt(self):
        assessment = self.make_assessment(master_prompt="Guide, don't answer.")
        chat = self.make_chat(self.member, assessment)
        payload = self.payload()

        self.assertIsNone(gate_turn(self.member, chat, payload))
        self.assertEqual(
            payload,
            {"message": "Explain the ruling", "system_prompt": "Guide, don't answer."},
        )

    def test_turn_in_an_old_chat_is_locked_during_the_window(self):
        chat = self.make_chat(self.member)
        self.make_assessment()

        self.assertEqual(
            gate_turn(self.member, chat, self.payload()), TurnRefusal.LOCKED
        )

    def test_turn_in_an_assessment_chat_is_refused_after_the_end(self):
        assessment = self.make_assessment(starts_in=-120, lasts=60)
        chat = self.make_chat(self.member, assessment)

        self.assertEqual(
            gate_turn(self.member, chat, self.payload()), TurnRefusal.ENDED
        )

    def test_ordinary_turn_is_left_alone(self):
        chat = self.make_chat(self.outsider)
        payload = self.payload()

        self.assertIsNone(gate_turn(self.outsider, chat, payload))
        self.assertEqual(payload, self.payload())

    def test_public_bot_turn_without_a_user_is_left_alone(self):
        chat = Conversation.active_objects.create(title="Bot chat")
        payload = self.payload()

        self.assertIsNone(gate_turn(None, chat, payload))
        self.assertEqual(payload, self.payload())


class AssessmentRecordTests(AssessmentTestCase):
    """An assessment chat stays readable to the instructor whatever the student does."""

    def setUp(self):
        self.assessment = self.make_assessment()
        self.chat = self.make_chat(
            self.member, self.assessment, "My question", "The answer"
        )
        self.question, self.answer = self.chat.messages.order_by("id")
        self.client = self.client_for(self.member)

    def test_deleting_the_chat_hides_it_but_keeps_the_row(self):
        response = self.client.delete(
            f"{CONVERSATIONS_URL}{self.chat.conversation_id}/"
        )

        self.assertEqual(response.status_code, 204)
        kept = Conversation._base_manager.get(pk=self.chat.pk)
        self.assertTrue(kept.is_deleted)
        self.assertFalse(Conversation.active_objects.filter(pk=self.chat.pk).exists())

    def test_deleting_an_ordinary_chat_still_removes_it(self):
        ordinary = self.make_chat(self.outsider)

        self.client_for(self.outsider).delete(
            f"{CONVERSATIONS_URL}{ordinary.conversation_id}/"
        )

        self.assertFalse(Conversation._base_manager.filter(pk=ordinary.pk).exists())

    def test_message_text_cannot_be_rewritten_over_rest(self):
        response = self.client.patch(
            f"/api/messages/{self.answer.pk}/",
            {"message": "A better answer"},
            format="json",
        )

        self.assertEqual(response.status_code, 403)
        self.answer.refresh_from_db()
        self.assertEqual(self.answer.message, "The answer")

    def test_message_still_takes_a_reaction(self):
        response = self.client.patch(
            f"/api/messages/{self.answer.pk}/",
            {"feedbackType": "like"},
            format="json",
        )

        self.assertEqual(response.status_code, 200)

    def test_deleting_a_message_keeps_the_row(self):
        response = self.client.delete(f"/api/messages/{self.question.pk}/")

        self.assertEqual(response.status_code, 204)
        self.assertTrue(Message._base_manager.get(pk=self.question.pk).is_deleted)

    def test_edits_close_with_the_window(self):
        self.assertIsNone(gate_turn(self.member, self.chat, {}))

        self.assessment.ends_at = self.assessment.starts_at + timedelta(minutes=1)
        self.assessment.save(update_fields=["ends_at"])

        self.assertEqual(gate_turn(self.member, self.chat, {}), TurnRefusal.ENDED)
