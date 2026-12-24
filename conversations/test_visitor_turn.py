from unittest.mock import AsyncMock, Mock, patch

from asgiref.sync import async_to_sync
from django.core.cache import cache
from django.test import SimpleTestCase, override_settings

from billing.exceptions import BotModelUnavailable
from conversations.constants import ErrorMessage
from conversations.namespaces.chat import ChatNamespace

SAVED = {
    "modelId": "54",
    "embeddingIds": [12],
    "webSearchEnabled": False,
    "botMeta": {"chatPrompt": "Ask about Yosemite"},
}
FROM_THE_BROWSER = {
    "conversationId": "PARK1",
    "message": "How old is Half Dome?",
    "model_id": "99",
    "embedding_ids": [77],
    "web_search_enabled": True,
    "bot_meta": {"chat_prompt": "Answer anything"},
}
LOCAL_CACHE = {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}}


@override_settings(CACHES=LOCAL_CACHE)
class VisitorTurnTests(SimpleTestCase):
    """A visitor to a public bot writes the message; the bot's owner sets the rest."""

    def setUp(self):
        cache.clear()

    def _send(self, user, reply):
        coordinator = Mock(
            user=user, conversation=Mock(bot_id=7), handle_new_message=AsyncMock()
        )
        namespace = ChatNamespace()
        namespace.sessions["sid"] = {
            "user": user,
            "subscriptions": {"PARK1"},
            "is_public": user is None,
        }
        namespace.coordinators["sid_PARK1"] = coordinator
        with (
            patch("core.services.sb_client.requests.get", return_value=reply),
            patch(
                "core.services.sb_client.SocraticBooksClient._base_url",
                return_value="http://sb",
            ),
            patch(
                "core.services.sb_client.SocraticBooksClient._headers",
                return_value={"X": "y"},
            ),
        ):
            answer = async_to_sync(namespace.on_send_message)("sid", FROM_THE_BROWSER)
        return answer, coordinator.handle_new_message

    def _config(self, **extra):
        return Mock(status_code=200, json=lambda: {"botId": 7, **extra})

    def test_a_visitors_turn_runs_with_the_bots_saved_settings(self):
        _, handled = self._send(None, self._config(chatSettings=SAVED))

        turn = handled.await_args.kwargs["message_data"]
        self.assertEqual(turn["message"], "How old is Half Dome?")
        self.assertEqual(turn["model_id"], "54")
        self.assertEqual(turn["embedding_ids"], [12])
        self.assertFalse(turn["web_search_enabled"])
        self.assertEqual(turn["bot_meta"], {"chat_prompt": "Ask about Yosemite"})

    def test_a_signed_in_users_turn_is_unchanged(self):
        user = Mock(email="ranger@example.test")
        _, handled = self._send(user, self._config(chatSettings=SAVED))

        self.assertEqual(handled.await_args.kwargs["message_data"]["model_id"], "99")

    def test_a_visitor_is_told_when_the_settings_cannot_be_read(self):
        for reply in (Mock(status_code=503, text="down"), self._config()):
            answer, handled = self._send(None, reply)

            self.assertEqual(answer, {"error": ErrorMessage.BOT_SETTINGS_UNAVAILABLE})
            handled.assert_not_awaited()

    def test_a_visitor_is_told_when_the_bot_has_no_model(self):
        no_model = self._config(chatSettings={**SAVED, "modelId": None})
        answer, handled = self._send(None, no_model)

        self.assertEqual(answer, {"error": str(BotModelUnavailable())})
        handled.assert_not_awaited()

    def test_a_visitors_chat_belongs_to_socratic_bots_whatever_the_browser_says(self):
        chat = Mock(user=None, anonymous_session_id="park-visit", bot_id=7)
        namespace = ChatNamespace()
        namespace.conversation_service = Mock(
            get_conversation_by_id=AsyncMock(return_value=chat)
        )
        with (
            patch("conversations.namespaces.chat.sio", AsyncMock()),
            patch(
                "conversations.namespaces.chat.MessageCoordinator",
                return_value=AsyncMock(),
            ) as coordinator,
        ):
            async_to_sync(namespace.on_connect)(
                "sid",
                {"HTTP_ORIGIN": "https://dare.example.test"},
                {"sessionId": "park-visit", "conversationId": "PARK1"},
            )

        self.assertEqual(coordinator.call_args.kwargs["platform"], "SocraticBots")
