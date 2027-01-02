from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from asgiref.sync import sync_to_async
from django.core.exceptions import ValidationError
from django.test import TransactionTestCase, override_settings

from billing.models import Wallet
from conversations.constants import ErrorCode, ErrorMessage, SenderType
from conversations.models import LLM, Conversation, Message
from conversations.services.message_coordinator import MessageCoordinator
from conversations.services.message_helpers.finalization_helpers import UNSAVED_REPLY
from conversations.services.tool_loop_service import ToolLoopResult, ToolLoopService
from conversations.test_tool_loop_resilience import _binding
from core.services.dtos import LLMStreamEvent
from notifications.models import Notification
from users.models import User


@override_settings(
    CACHES={"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}}
)
class LastErrorTests(TransactionTestCase):
    """A chat remembers why its latest attempt failed, until one goes through."""

    def setUp(self):
        self.user = User.objects.create_user(
            email="last-error@example.test", password="test-only"
        )
        self.chat = Conversation.active_objects.create(user=self.user)
        self.reply = Message.active_objects.create(
            conversation=self.chat, sender_type=SenderType.AI_ASSISTANT, message=""
        )
        self.coordinator = MessageCoordinator(
            conversation=self.chat, user=self.user, send_callback=AsyncMock()
        )
        self.coordinator._finalize_message = AsyncMock()
        # Transactions commit here, and this must not reach a running server.
        publish = patch("notifications.services.publish")
        publish.start()
        self.addCleanup(publish.stop)

    async def run_turn(self, makes_an_image=False, **outcome):
        self.coordinator.tool_loop_service = SimpleNamespace(run=AsyncMock(**outcome))
        request = MagicMock()
        request.requires_audio_transcription.return_value = False
        request.requires_image_generation.return_value = makes_an_image
        request.requires_mcp_tools.return_value = False
        request.dare_tool_slugs = ()
        request.context.history_limit = self.chat.history_limit
        request.context.use_memory = False
        with patch(
            "conversations.services.message_coordinator."
            "LLMQueryRequestBuilder.from_message_data",
            return_value=request,
        ):
            await self.coordinator._run_generation(
                message_data={"message": "test"},
                message_obj=self.reply,
                llm=LLM(provider="openai", is_image_generator=makes_an_image),
            )
        return await self.last_error()

    async def last_error(self):
        await self.chat.arefresh_from_db()
        return self.chat.last_error

    async def test_a_provider_failure_is_kept_and_the_next_answer_clears_it(self):
        failed = ToolLoopResult(
            text="Error: Too many requests", provider_failure="Too many requests"
        )
        error = await self.run_turn(return_value=failed)
        self.assertEqual(
            (error["code"], error["message"]),
            (ErrorCode.AI_RESPONSE_ERROR, "Too many requests"),
        )
        self.assertIsNone(
            await self.run_turn(return_value=ToolLoopResult(text="Here you go."))
        )

    @patch("conversations.services.reply_news.is_watched", return_value=True)
    async def test_in_the_chat_only_an_answer_that_ran_and_failed_is_news(self, _):
        await self.run_turn(return_value=ToolLoopResult(text="Here you go."))
        await self.coordinator.send_error(
            ErrorCode.INSUFFICIENT_CREDITS, ErrorMessage.INSUFFICIENT_CREDITS
        )
        self.assertFalse(await Notification.objects.aexists())

        await self.run_turn(return_value=ToolLoopResult())
        told = await Notification.objects.aget()
        self.assertEqual(
            (told.user_id, told.action_url),
            (self.user.pk, f"/conversation/{self.chat.conversation_id}"),
        )

    async def test_each_other_way_to_fail_says_what_happened(self):
        for outcome, message in (
            ({"return_value": ToolLoopResult(timed_out=True)}, "MODEL_STALLED"),
            ({"return_value": ToolLoopResult()}, "EMPTY_RESPONSE"),
            ({"side_effect": RuntimeError("bug")}, "STREAM_ERROR"),
        ):
            with self.subTest(message=message):
                error = await self.run_turn(**outcome)
                self.assertEqual(error["message"], getattr(ErrorMessage, message))

    async def test_an_image_that_fails_ends_its_reply(self):
        async def broken(_request):
            raise RuntimeError("bug")
            yield

        async def silent(_request):
            return
            yield

        await Wallet.objects.filter(user=self.coordinator.user).aupdate(balance=5)
        for query, message in ((broken, "STREAM_ERROR"), (silent, "EMPTY_RESPONSE")):
            with self.subTest(message=message):
                self.coordinator._finalize_message.reset_mock()
                self.coordinator.llm_service = SimpleNamespace(query=query)
                error = await self.run_turn(makes_an_image=True)
                self.assertEqual(error["message"], getattr(ErrorMessage, message))
                # Left empty, it would look like a reply that a restart cut off.
                ended = self.coordinator._finalize_message.await_args.kwargs
                self.assertTrue(ended["ai_response"])

    async def test_an_answer_that_cannot_be_paid_is_not_ready_and_says_so(self):
        del self.coordinator._finalize_message
        self.coordinator.billing_service = SimpleNamespace(
            finalize_ai_message=MagicMock(
                side_effect=ValidationError("Insufficient wallet balance")
            )
        )
        error = await self.run_turn(return_value=ToolLoopResult(text="Here you go."))
        self.assertIn("Insufficient wallet balance", error["message"])
        await self.reply.arefresh_from_db()
        self.assertEqual(self.reply.message, UNSAVED_REPLY)
        self.assertFalse(await Notification.objects.aexists())

    async def test_a_refused_send_is_kept(self):
        await self.coordinator.send_error(
            ErrorCode.INSUFFICIENT_CREDITS, ErrorMessage.INSUFFICIENT_CREDITS
        )
        error = await self.last_error()
        self.assertEqual(error["code"], ErrorCode.INSUFFICIENT_CREDITS)

    async def test_a_stopped_answer_is_not_an_error(self):
        self.coordinator._finalize_cancelled_turn = AsyncMock()

        async def stopped(**_):
            # What the loop does with Stop: swallow it and report the turn.
            return ToolLoopResult(text="Half", cancelled=True)

        self.assertIsNone(await self.run_turn(side_effect=stopped))

    async def test_the_loop_reports_the_providers_failure(self):
        class Refusing:
            async def prepare_chat(self, request, messages=None):
                return SimpleNamespace(
                    ai_service=SimpleNamespace(billing_mode="wallet"),
                    held_tools={},
                    messages=[],
                    tools=None,
                    memory_context=[],
                    context_trace=None,
                )

            async def stream_round(self, *_, **__):
                yield LLMStreamEvent.provider_failure("Overloaded")

        result = await ToolLoopService(Refusing()).run(
            request=SimpleNamespace(),
            binding=await sync_to_async(_binding)(self.reply, AsyncMock()),
            retrieval_scope=None,
        )
        self.assertEqual(result.provider_failure, "Overloaded")
        self.assertEqual(result.text, "Error: Overloaded")
