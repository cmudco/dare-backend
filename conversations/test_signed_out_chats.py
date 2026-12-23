"""A signed-out visitor chats with a bot, whose owner pays, and with nothing else."""

from unittest.mock import AsyncMock, patch

from asgiref.sync import async_to_sync
from django.contrib.auth import get_user_model
from django.test import TransactionTestCase, override_settings
from rest_framework.test import APIClient
from socketio.exceptions import ConnectionRefusedError

from billing.exceptions import PaymentRequiredError
from conversations.models import Conversation
from conversations.namespaces.chat import ChatNamespace
from core.services.api_key_service import get_chat_dispatch_credentials_sync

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

    def test_a_turn_without_a_user_or_bot_gets_no_key(self):
        with self.assertRaises(PaymentRequiredError):
            get_chat_dispatch_credentials_sync("claude", None)
