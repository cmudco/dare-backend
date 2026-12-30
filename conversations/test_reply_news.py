"""What a user is told about answers while they are somewhere else in DARE."""

from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase

from artifacts.constants import ArtifactKind
from artifacts.services.artifact_service import create_artifact_sync, turn_into_drafts
from conversations.constants import SenderType
from conversations.models import Conversation, Message
from conversations.services.reply_news import (
    announce_approval_needed,
    announce_finished_reply,
    approval_settled,
)
from core.services.tool_loop.policy import ProposedCall
from notifications.constants import NotificationStatus
from notifications.models import Notification
from projects.models import PersonalProject


class AwayFromTheChatTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(
            email="reply-news@example.com", password="x"
        )
        self.project = PersonalProject.objects.create(user=self.user, name="Parks")
        self.chat = Conversation.active_objects.create(
            user=self.user, title="Zion", project=self.project
        )

    def reply(self, **fields):
        return Message.active_objects.create(
            conversation=self.chat, sender_type=SenderType.AI_ASSISTANT, **fields
        )

    def test_a_finished_reply_is_news_only_to_someone_who_left_the_chat(self):
        with patch("conversations.services.reply_news.is_watched", return_value=True):
            announce_finished_reply(self.reply())
        self.assertFalse(Notification.objects.exists())

        for _again in range(2):
            announce_finished_reply(self.reply())
        visual = self.reply()
        create_artifact_sync(
            conversation=self.chat,
            message=visual,
            title="Park visits",
            content="bars()",
            kind=ArtifactKind.VISUAL,
            source_tool="make",
        )
        announce_finished_reply(visual)
        turn_into_drafts(visual)
        announce_finished_reply(visual)

        *replies, made, written_anew = Notification.objects.order_by("pk")
        self.assertEqual(
            [news.title for news in (*replies, written_anew)],
            ["Your reply is ready"] * 3,
        )
        self.assertEqual(made.title, "Visual “Park visits” is ready")
        self.assertEqual((made.message, made.project), ("In “Zion”.", self.project))

    def test_a_chat_that_waits_for_approval_asks_until_it_is_answered(self):
        call = ProposedCall(
            id="1",
            name="web",
            origin="provider",
            server_slug="",
            bare_name="web",
            arguments={},
            round_index=0,
            asks_for="web_search",
        )
        announce_approval_needed(self.chat, 7, [call])
        news = Notification.objects.get()
        self.assertEqual(news.title, "OK to use Web Search?")
        self.assertEqual(news.status, NotificationStatus.UNREAD)

        approval_settled(self.user.pk, [7])
        news.refresh_from_db()
        self.assertEqual(news.status, NotificationStatus.READ)

        # The same reply can ask for the same thing again.
        announce_approval_needed(self.chat, 7, [call])
        self.assertTrue(
            Notification.objects.filter(status=NotificationStatus.UNREAD).exists()
        )
