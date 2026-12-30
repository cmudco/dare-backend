"""Socratic Bots reads a bot's chats with the service key, one bot at a time."""

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from conversations.constants import ConversationSource, SenderType
from conversations.models import Conversation, Message

BOT_ID = 7
VISITORS = "/api/anonymous-conversations/"


@override_settings(DARE_INTERNAL_KEY="shared-secret")
class BotChatTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(
            email="ranger@example.test", password="test-password-123"
        )
        self.visitor_chat = self.make_chat(
            title="Yosemite trails", anonymous_session_id="visitor-session"
        )
        self.student_chat = self.make_chat(title="Zion trails", user=self.user)
        self.socratic_bots = APIClient(HTTP_X_INTERNAL_KEY="shared-secret")
        self.signed_in = APIClient()
        self.signed_in.force_authenticate(self.user)

    @staticmethod
    def make_chat(**fields):
        fields = {
            "source": ConversationSource.SOCRATIC_BOTS,
            "bot_id": BOT_ID,
            **fields,
        }
        chat = Conversation.active_objects.create(**fields)
        Message.active_objects.create(
            conversation=chat, sender_type=SenderType.PLAYER, message="Which trail?"
        )
        return chat

    @staticmethod
    def messages_url(chat):
        return f"/api/internal/conversations/{chat.conversation_id}/messages/"

    def test_only_the_service_key_opens_the_endpoints(self):
        for url in (
            VISITORS,
            self.messages_url(self.visitor_chat),
            "/api/internal/user-conversations/",
        ):
            query = {"bot_id": BOT_ID, "user_id": self.user.pk}
            with self.subTest(url=url):
                self.assertEqual(self.signed_in.get(url, query).status_code, 403)
                self.assertEqual(self.socratic_bots.get(url, query).status_code, 200)

    def test_visitor_chats_are_listed_without_their_session(self):
        self.make_chat(anonymous_session_id="other-session", bot_id=BOT_ID + 1)
        untitled = self.make_chat(title="", anonymous_session_id="untitled-session")

        response = self.socratic_bots.get(VISITORS, {"bot_id": BOT_ID})

        self.assertEqual(
            {chat["conversation_id"] for chat in response.data["conversations"]},
            {self.visitor_chat.conversation_id, untitled.conversation_id},
        )
        self.assertNotIn("session", response.content.decode())

    def test_messages_are_read_through_the_chats_own_bot(self):
        for chat in (self.visitor_chat, self.student_chat):
            response = self.socratic_bots.get(
                self.messages_url(chat), {"bot_id": BOT_ID}
            )
            self.assertEqual(response.data["title"], chat.title)
            self.assertEqual(response.data["total_count"], 1)

        dare_chat = self.make_chat(
            user=self.user, bot_id=None, source=ConversationSource.DARE
        )
        for chat, query, expected in (
            (self.visitor_chat, {"bot_id": BOT_ID + 1}, 404),
            (dare_chat, {"bot_id": BOT_ID}, 404),
            (dare_chat, {}, 400),
        ):
            with self.subTest(query=query, expected=expected):
                response = self.socratic_bots.get(self.messages_url(chat), query)
                self.assertEqual(response.status_code, expected)
