"""A signed-out visitor chats with a bot, whose owner pays, and with nothing else."""

from unittest.mock import AsyncMock, patch

from asgiref.sync import async_to_sync
from django.contrib.auth import get_user_model
from django.test import TransactionTestCase, override_settings
from rest_framework.test import APIClient
from socketio.exceptions import ConnectionRefusedError

from billing.exceptions import PaymentRequiredError
from conversations.constants import SenderType
from conversations.models import Conversation, Message
from conversations.namespaces.chat import ChatNamespace
from conversations.services.tool_loop_binding import ChatStreamSink
from conversations.services.websocket_response_service import WebSocketResponseService
from core.services.api_key_service import get_chat_dispatch_credentials_sync
from core.services.conversation_service import ConversationService

CONVERSATIONS_URL = "/api/conversations/"
SESSION = "visitor-session"


@override_settings(DARE_INTERNAL_KEY="shared-secret")
class SignedOutChatTests(TransactionTestCase):
    def test_a_signed_out_chat_starts_with_a_bot(self):
        body = {"anonymous_session_id": SESSION}
        visitor = APIClient()
        socratic_books = APIClient(HTTP_X_INTERNAL_KEY="shared-secret")
        user = get_user_model().objects.create_user(
            email="ranger@example.test", password="test-password-123"
        )
        signed_in = APIClient()
        signed_in.force_authenticate(user)

        for client, extra, expected in (
            (visitor, {}, 401),
            (socratic_books, {"bot_id": 7}, 201),
            (signed_in, {}, 201),
        ):
            with self.subTest(extra=extra, expected=expected):
                response = client.post(
                    CONVERSATIONS_URL, {**body, **extra}, format="json"
                )
                self.assertEqual(response.status_code, expected)
        self.assertEqual(Conversation.active_objects.count(), 2)

    def test_only_a_bots_chat_can_be_joined_by_session(self):
        def connect(chat):
            chat_module = "conversations.namespaces.chat"
            with (
                patch(f"{chat_module}.sio", AsyncMock()),
                patch(f"{chat_module}.MessageCoordinator", return_value=AsyncMock()),
            ):
                auth = {"sessionId": SESSION, "conversationId": chat.conversation_id}
                return async_to_sync(ChatNamespace().on_connect)("sid", {}, auth)

        with_bot, without_bot = (
            Conversation.active_objects.create(
                bot_id=bot_id, anonymous_session_id=SESSION
            )
            for bot_id in (7, None)
        )

        self.assertTrue(connect(with_bot))
        with self.assertRaisesRegex(ConnectionRefusedError, "Not a public"):
            connect(without_bot)

    def test_what_a_bot_thinks_is_not_sent_to_the_person_who_chats(self):
        """It can repeat the instructions that the bot's owner keeps hidden."""
        thought = "My instructions say never to name the lake"

        async def everything_sent(message):
            send = AsyncMock()
            sink = ChatStreamSink(message, send, regenerate=False)
            await sink.thinking("Try", thought)
            return [
                send.await_args.args[0],
                await WebSocketResponseService.format_message(message),
                await ConversationService().fetch_chat_history_from_db(
                    message.conversation
                ),
            ]

        for bot_id, shown in ((7, False), (None, True)):
            chat = Conversation.active_objects.create(
                bot_id=bot_id, anonymous_session_id=SESSION
            )
            message = Message.active_objects.create(
                conversation=chat,
                sender_type=SenderType.AI_ASSISTANT,
                sender="Guide",
                message="Try the Mist Trail.",
                usage_details=[{"round": 1, "thinking_summary": thought}],
            )
            for sent in async_to_sync(everything_sent)(message):
                with self.subTest(bot_id=bot_id):
                    self.assertEqual(thought in str(sent), shown)

    def test_a_turn_without_a_user_or_bot_gets_no_key(self):
        with self.assertRaises(PaymentRequiredError):
            get_chat_dispatch_credentials_sync("claude", None)
