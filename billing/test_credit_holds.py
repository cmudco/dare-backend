"""Nobody spends the same credit twice, and a public bot stops when its owner can't pay."""

import asyncio
from datetime import timedelta
from decimal import Decimal
from threading import Barrier, Thread
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from asgiref.sync import async_to_sync
from django.db import connection
from django.test import TestCase, TransactionTestCase
from django.utils import timezone

from billing.holds import RunningCharge, free_credit
from billing.models import CreditHold, Transaction, Wallet
from conversations.constants import ErrorCode, SenderType
from conversations.models import LLM, Conversation, Message, ProviderAPIKey
from conversations.services.message_coordinator import MessageCoordinator
from conversations.services.tool_loop_service import ToolLoopService
from core.services.dtos import LLMDescriptor
from core.services.sb_client import BotBillingConfig
from users.models import User

SB_CLIENT = "core.services.sb_client.SocraticBooksClient"
BOT_ID = 7


def make_user(email, balance):
    user = User.objects.create_user(email=email, password="x")
    Wallet.objects.filter(user=user).update(balance=Decimal(balance))
    return user


def begin(charge, expected, minimum="0.10"):
    return charge.begin(Decimal(expected), minimum=Decimal(minimum))


class CreditHoldTests(TestCase):
    def setUp(self):
        self.user = make_user("ranger@example.com", "1.00")

    def test_a_second_call_gets_only_what_the_first_leaves(self):
        first, second = RunningCharge(self.user), RunningCharge(self.user)

        self.assertTrue(begin(first, "0.95"))
        self.assertFalse(begin(second, "0.95"))
        self.assertEqual(free_credit(self.user), Decimal("0.05"))

        first.end()
        self.assertTrue(begin(second, "0.95"))

    def test_a_long_chat_can_use_up_a_small_balance(self):
        self.assertTrue(begin(RunningCharge(self.user), "3.00"))

    def test_when_credit_runs_short_the_newest_call_stops(self):
        first, second = RunningCharge(self.user), RunningCharge(self.user)
        begin(first, "0.20")
        begin(second, "0.20")

        self.assertTrue(first.covers(Decimal("0.70")))
        self.assertFalse(second.covers(Decimal("0.40")))
        self.assertTrue(first.covers(Decimal("0.90")))

    def test_a_hold_left_by_a_crash_stops_counting(self):
        begin(RunningCharge(self.user), "0.95")
        CreditHold.objects.update(expires_at=timezone.now() - timedelta(seconds=1))

        call = RunningCharge(self.user)
        self.assertTrue(begin(call, "0.95"))
        call.end()
        self.assertFalse(CreditHold.objects.exists())

    def test_a_call_that_outlives_its_hold_sets_credit_aside_again(self):
        waiting, other = RunningCharge(self.user), RunningCharge(self.user)
        begin(waiting, "0.50")
        CreditHold.objects.update(expires_at=timezone.now() - timedelta(seconds=1))
        other.end()

        self.assertTrue(waiting.covers(Decimal("0.50")))
        self.assertEqual(free_credit(self.user), Decimal("0.50"))


class SimultaneousCallsTests(TransactionTestCase):
    def test_calls_sent_at_the_same_moment_share_one_balance(self):
        user = make_user("ranger@example.com", "1.00")
        ready = Barrier(6)
        started = []

        def send():
            try:
                ready.wait()
                started.append(begin(RunningCharge(user), "0.95"))
            finally:
                connection.close()

        threads = [Thread(target=send) for _ in range(6)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

        self.assertEqual(sorted(started), [False] * 5 + [True])


class PublicBotTests(TransactionTestCase):
    def setUp(self):
        self.owner = make_user("owner@example.com", "1.00")
        self.llm = LLM.objects.create(
            name="Ranger model",
            identifier="ranger-model",
            provider="claude",
            input_token_rate_per_million=Decimal("1"),
            output_token_rate_per_million=Decimal("10"),
        )
        ProviderAPIKey._default_manager.update_or_create(
            provider="claude", defaults={"api_key": "sk-dare"}
        )
        self.owner_id = self.owner.pk
        self.budget_used = Decimal("0")
        for target, replacement in (
            (f"{SB_CLIENT}.get_bot_billing_config", Mock(side_effect=self._config)),
            (f"{SB_CLIENT}.update_bot_budget", Mock()),
        ):
            patcher = patch(target, replacement)
            patcher.start()
            self.addCleanup(patcher.stop)
            setattr(self, target.rsplit(".", 1)[1], replacement)
        self.chat = Conversation.active_objects.create(
            bot_id=BOT_ID, anonymous_session_id="visitor"
        )
        self.coordinator = MessageCoordinator(self.chat, user=None)
        self.coordinator.send_error = AsyncMock()

    def _config(self, bot_id):
        return BotBillingConfig(
            bot_id=bot_id,
            owner_dare_user_id=self.owner_id,
            budget=Decimal("20"),
            budget_used=self.budget_used,
            is_publicly_deployed=True,
            is_active=True,
            chat_model_ref=str(self.llm.pk),
        )

    def _reply(self):
        return Message.active_objects.create(
            conversation=self.chat,
            sender_type=SenderType.AI_ASSISTANT,
            message="",
            llm=self.llm,
        )

    def _answer(self, output_tokens):
        return async_to_sync(self.coordinator._finalize_message)(
            message_obj=self._reply(),
            ai_response="Half Dome is about 90 million years old.",
            token_usage={"input_tokens": 0, "output_tokens": output_tokens},
        )

    def _refused(self):
        return async_to_sync(self.coordinator._refused_by_billing)(
            LLMDescriptor.from_llm(self.llm)
        )

    def test_a_visitor_is_answered_only_while_the_owner_has_credit(self):
        self.assertFalse(self._refused())

        Wallet.objects.filter(user=self.owner).update(balance=0)

        self.assertTrue(self._refused())
        code, text = self.coordinator.send_error.await_args.args
        self.assertEqual(code, ErrorCode.INSUFFICIENT_CREDITS)
        self.assertIn("owner", text)

    def test_a_bot_without_an_owner_answers_no_visitor(self):
        self.owner_id = None

        self.assertTrue(self._refused())

    def test_an_answer_is_charged_after_others_used_up_the_budget(self):
        self.budget_used = Decimal("20")

        self.assertTrue(self._refused())
        self.assertTrue(self._answer(output_tokens=10_000))
        self.assertEqual(Wallet.objects.get(user=self.owner).balance, Decimal("0.9"))

    def test_a_progress_check_is_charged_like_the_answer(self):
        async def assess(**kwargs):
            yield "Knows the trail", {"input_tokens": 0, "output_tokens": 10_000}

        service = SimpleNamespace(
            assess_learning_progress=assess, _save_progress_assessment=AsyncMock()
        )
        self.coordinator.learning_progress_service = service
        reply = self._reply()
        with patch(
            "conversations.services.message_helpers.learning_progress_helpers."
            "update_message_learning_progress",
            AsyncMock(),
        ):
            async_to_sync(self.coordinator._run_learning_progress_stream)(
                {"bot_meta": {"learning_goals": "Trails", "tracking_prompt": "Track"}},
                reply,
                self.llm,
            )

        charge = Transaction.objects.get(user=self.owner)
        self.assertEqual((charge.amount, charge.bot_id), (Decimal("0.1"), BOT_ID))
        self.update_bot_budget.assert_called_once_with(BOT_ID, Decimal("0.1"))
        self.assertFalse(CreditHold.objects.exists())

    def test_an_answer_past_the_balance_is_charged_and_counted(self):
        self.assertTrue(self._answer(output_tokens=300_000))
        self.assertEqual(Wallet.objects.get(user=self.owner).balance, Decimal("-2"))
        self.assertEqual(Transaction.objects.get(user=self.owner).bot_id, BOT_ID)
        self.update_bot_budget.assert_called_once_with(BOT_ID, Decimal("3"))


class ToolLoopCreditTests(TestCase):
    def run_turn(self, expect):
        prepared = SimpleNamespace(
            messages=[{"role": "user", "content": "Plan a trail"}],
            tools=None,
            context_trace=None,
            held_tools={},
        )
        llm_service = SimpleNamespace(
            prepare_chat=AsyncMock(return_value=prepared), stream_round=Mock()
        )
        binding = SimpleNamespace(
            store=SimpleNamespace(turn_key="1"),
            policy=SimpleNamespace(opening_note=AsyncMock(return_value=None)),
            gate=SimpleNamespace(expect=expect),
            send_callback=AsyncMock(),
            correlation={},
        )

        result = async_to_sync(ToolLoopService(llm_service).run)(
            request=None, binding=binding, retrieval_scope=None
        )

        llm_service.stream_round.assert_not_called()
        return result

    def test_a_turn_without_credit_never_reaches_the_model(self):
        refusal = {"error": "insufficient_balance", "message": "No credit"}
        expect = AsyncMock(return_value=(False, refusal))

        result = self.run_turn(expect)

        self.assertTrue(result.interrupted)
        self.assertEqual(result.error_response, refusal)
        self.assertGreater(expect.await_args.args[0], 0)

    def test_stop_while_credit_is_set_aside_ends_the_turn(self):
        expect = AsyncMock(side_effect=asyncio.CancelledError)

        self.assertTrue(self.run_turn(expect).cancelled)
