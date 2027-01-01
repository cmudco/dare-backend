"""Every call is paid by the wallet that answered it, however the account is set up."""

from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from asgiref.sync import async_to_sync
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from api_keys.constants import BillingModeChoice
from api_keys.models import UserProviderAPIKey
from billing.constants import UserWalletPreferenceTypeChoice
from billing.models import Transaction, UserWalletPreference, Wallet
from conversations.constants import ConversationSource, SenderType
from conversations.models import LLM, Conversation, Message
from conversations.services.ensemble_service import DeliberationTracker
from core.services.billing_service import BillingService
from core.services.llm_service import LLMService
from core.services.turn_credit import TurnCredit
from feature_flags.models import FeatureFlag
from users.models import User
from workflows.constants import WorkflowRunStepStatus
from workflows.handlers.base import ExecutionNode, NodeExecutionContext
from workflows.handlers.step_handler import StepNodeHandler
from workflows.models import StepNodeData, Workflow, WorkflowNode, WorkflowRun

TOKENS = {"input_tokens": 1_000_000, "output_tokens": 1_000_000}
TURN_COST = Decimal("3")


def make_llm(provider):
    return LLM.objects.create(
        name=f"{provider} model",
        identifier=f"{provider}-paying-wallet",
        provider=provider,
        input_token_rate_per_million=Decimal("1"),
        output_token_rate_per_million=Decimal("2"),
    )


class PayingWalletTestCase(TestCase):
    def setUp(self):
        connections = patch("channels.db.close_old_connections")
        connections.start()
        self.addCleanup(connections.stop)
        FeatureFlag.objects.update_or_create(
            key="enable_byok", defaults={"default_enabled": True}
        )
        self.user = User.objects.create_user(email="ranger@example.com", password="x")
        self.claude = make_llm("claude")
        self.openai = make_llm("openai")
        self.set_balance("10")

    def set_balance(self, amount):
        Wallet.objects.filter(user=self.user).update(balance=Decimal(amount))
        self.user = User.objects.get(pk=self.user.pk)

    def balance(self):
        return Wallet.objects.get(user=self.user).balance

    def use_own_claude_key(self):
        UserProviderAPIKey.active_objects.update_or_create(
            user=self.user, provider="claude", defaults={"api_key": "sk-own"}
        )
        preference = UserWalletPreference.get_or_create_for(self.user)
        preference.active_wallet_type = UserWalletPreferenceTypeChoice.BYO
        preference.save()
        self.user = User.objects.get(pk=self.user.pk)


class ChatBillingTests(PayingWalletTestCase):
    def finalize(self, llm, source=ConversationSource.DARE, **usage):
        conversation = Conversation.active_objects.create(
            user=self.user, conversation_id="trail-chat", source=source
        )
        message = Message.active_objects.create(
            conversation=conversation,
            sender_type=SenderType.AI_ASSISTANT,
            message="",
            llm=llm,
        )
        BillingService().finalize_ai_message(message, "Answer", {**TOKENS, **usage})

    def dispatched_billing_mode(self, llm):
        with patch(
            "core.services.api_key_service.get_provider_api_key_sync",
            return_value="sk-dare",
        ):
            service = async_to_sync(LLMService()._get_ai_service)(llm, self.user)
        return service.billing_mode

    def test_a_key_for_one_provider_does_not_pay_for_another(self):
        self.use_own_claude_key()

        self.assertEqual(
            self.dispatched_billing_mode(self.claude), BillingModeChoice.OWN_API
        )
        self.assertEqual(
            self.dispatched_billing_mode(self.openai), BillingModeChoice.WALLET
        )

    def test_a_turn_on_dares_key_is_charged_to_a_user_with_an_own_key(self):
        self.use_own_claude_key()

        self.finalize(self.openai, billing_mode=BillingModeChoice.WALLET)

        self.assertEqual(self.balance(), Decimal("10") - TURN_COST)

    def test_a_turn_on_the_users_key_is_free(self):
        self.finalize(self.claude, billing_mode=BillingModeChoice.OWN_API)

        self.assertEqual(self.balance(), Decimal("10"))
        self.assertEqual(
            Transaction.objects.get(user=self.user, llm=self.claude).amount, 0
        )

    def test_a_chat_without_a_bot_is_charged_whatever_its_label(self):
        self.finalize(self.openai, source=ConversationSource.SOCRATIC_BOTS)

        self.assertEqual(self.balance(), Decimal("10") - TURN_COST)

    def test_credit_is_needed_only_where_the_wallet_pays(self):
        self.use_own_claude_key()
        self.set_balance("0")
        has_credit = async_to_sync(BillingService().check_sufficient_credits)

        self.assertTrue(has_credit(self.user, self.claude))
        self.assertFalse(has_credit(self.user, self.openai))

    def test_credit_is_read_when_it_is_needed(self):
        has_credit = async_to_sync(BillingService().check_sufficient_credits)
        self.assertTrue(has_credit(self.user, self.openai))

        Wallet.objects.filter(user=self.user).update(balance=0)

        self.assertFalse(has_credit(self.user, self.openai))

    def test_an_answer_on_the_users_key_is_not_cut_off_by_an_empty_wallet(self):
        self.set_balance("0")
        own_key = {**TOKENS, "billing_mode": BillingModeChoice.OWN_API}

        for llm, usage, may_go_on in (
            (self.claude, own_key, True),
            (self.openai, TOKENS, False),
        ):
            with self.subTest(llm=llm.name):
                credit = TurnCredit(BillingService(), llm, lambda: self.user)
                allowed, _ = async_to_sync(credit.check)(usage)
                self.assertEqual(allowed, may_go_on)


class PanelBillingTests(PayingWalletTestCase):
    def tracker(self, **billing_modes):
        participants = {
            llm.provider: SimpleNamespace(
                llm=llm,
                billing_mode=billing_modes[llm.provider],
                input_tokens=TOKENS["input_tokens"],
                output_tokens=TOKENS["output_tokens"],
            )
            for llm in (self.claude, self.openai)
        }
        tracker = DeliberationTracker.__new__(DeliberationTracker)
        tracker.participants = participants
        tracker.web_search_sources = []
        tracker._billing = BillingService()
        return tracker

    def test_a_panel_charges_only_the_seats_the_wallet_paid_for(self):
        totals = self.tracker(
            claude=BillingModeChoice.OWN_API, openai=BillingModeChoice.WALLET
        ).usage_totals()

        self.assertEqual(totals["cost"], float(TURN_COST))
        self.assertEqual(totals["billing_mode"], BillingModeChoice.WALLET)


@override_settings(
    CACHES={"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}}
)
class WorkflowStepBillingTests(PayingWalletTestCase):
    def run_step(self, llm, stream_error=None, **usage):
        workflow = Workflow.active_objects.create(user=self.user)
        data = StepNodeData.objects.create(llm=llm, text_input="Summarize")
        node = WorkflowNode.objects.create(
            workflow=workflow,
            node_id="step",
            node_type="step",
            position_x=0,
            position_y=0,
            data_object=data,
        )
        run = WorkflowRun.objects.create(workflow=workflow, user=self.user)
        handler = StepNodeHandler()
        handler.tool_loop_service.run = AsyncMock(
            return_value=SimpleNamespace(
                text="Done",
                token_usage={**TOKENS, **usage},
                timed_out=stream_error is not None,
                stream_error=stream_error,
                interrupted=False,
            )
        )
        result = async_to_sync(handler.execute)(
            ExecutionNode(id="step", type="step", label="Summary", db_node=node),
            NodeExecutionContext(
                workflow_run=run, previous_results={}, send_callback=AsyncMock()
            ),
        )
        return result, handler.tool_loop_service.run, run

    def test_a_step_does_not_start_on_an_empty_wallet(self):
        self.set_balance("0")

        result, model_call, run = self.run_step(self.openai)

        self.assertFalse(result.success)
        self.assertIn("Insufficient wallet balance", result.error)
        model_call.assert_not_awaited()
        self.assertEqual(run.steps.get().status, WorkflowRunStepStatus.FAILED)

    def test_a_step_is_charged_in_full_even_past_the_balance(self):
        self.set_balance("1")

        result, _, _ = self.run_step(self.openai)

        self.assertTrue(result.success)
        self.assertEqual(self.balance(), Decimal("1") - TURN_COST)

    def test_a_step_says_what_broke_it(self):
        result, _, _ = self.run_step(
            self.openai, stream_error=ConnectionError("provider hung up")
        )

        self.assertFalse(result.success)
        self.assertIn("provider hung up", result.error)

    def test_a_step_on_the_users_key_runs_on_an_empty_wallet(self):
        self.use_own_claude_key()
        self.set_balance("0")

        result, _, _ = self.run_step(
            self.claude, billing_mode=BillingModeChoice.OWN_API
        )

        self.assertTrue(result.success)
        self.assertEqual(self.balance(), 0)


@override_settings(DARE_INTERNAL_KEY="internal")
class ChatSourceTests(PayingWalletTestCase):
    """Only the Socratic Bots backend can label a chat as its own."""

    def created_source(self, **headers):
        client = APIClient()
        client.force_authenticate(self.user)
        with patch("users.utils.SOCRATIC_BOTS_FRONTEND_URL", "https://sb.example.com"):
            response = client.post(
                "/api/conversations/",
                {"conversation_id": "trail-chat"},
                format="json",
                HTTP_ORIGIN="https://sb.example.com",
                **headers,
            )
        self.assertEqual(response.status_code, 201, response.data)
        return Conversation.active_objects.get(conversation_id="trail-chat").source

    def test_an_origin_header_is_not_enough(self):
        self.assertEqual(self.created_source(), ConversationSource.DARE)

    def test_the_internal_key_is(self):
        self.assertEqual(
            self.created_source(HTTP_X_INTERNAL_KEY="internal"),
            ConversationSource.SOCRATIC_BOTS,
        )
