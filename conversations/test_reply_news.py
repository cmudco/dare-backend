"""What a user is told about answers while they are somewhere else in DARE."""

from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase
from rest_framework.test import APIClient

from artifacts.constants import ArtifactKind
from artifacts.services.artifact_service import create_artifact_sync, turn_into_drafts
from conversations.constants import SenderType
from conversations.models import Conversation, Message
from conversations.services.next_step import next_action
from conversations.services.reply_news import (
    announce_approval_needed,
    announce_failed_reply,
    announce_finished_reply,
    approval_settled,
    chat_moves_on,
)
from core.services.tool_loop.policy import ProposedCall
from notifications.constants import NotificationStatus
from notifications.models import Notification
from notifications.services import waiting_for
from projects.models import PersonalProject
from projects.services.project_service import delete_project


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
        with patch("conversations.services.reply_news.is_watched", return_value=True):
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

    def test_a_next_step_is_told_to_someone_in_the_chat_until_it_is_taken(self):
        step = next_action("Look up the shuttle times", rounds_capped=False)
        with patch("conversations.services.reply_news.is_watched", return_value=True):
            announce_finished_reply(self.reply(next_action=step))
        news = Notification.objects.get()
        self.assertEqual(news.title, "“Zion” waits for your next step")
        self.assertEqual(news.message, "Look up the shuttle times")
        self.assertEqual(list(waiting_for(self.user)), [news])

        chat_moves_on(self.user.pk, self.chat.pk)
        self.assertFalse(waiting_for(self.user).exists())

    def test_a_failed_reply_stops_asking_once_the_chat_goes_on_or_is_deleted(self):
        other = Conversation.active_objects.create(user=self.user, title="Acadia")
        announce_failed_reply(other.pk)
        announce_failed_reply(self.chat.pk)
        chat_moves_on(self.user.pk, self.chat.pk)
        [left] = Notification.objects.filter(status=NotificationStatus.UNREAD)
        self.assertIn("Acadia", left.title)

        project = PersonalProject.objects.create(user=self.user, name="Maine")
        Conversation.active_objects.filter(pk=other.pk).update(project=project)
        with self.captureOnCommitCallbacks(execute=True):
            delete_project(project, delete_conversations=True)
        left.refresh_from_db()
        self.assertEqual(left.status, NotificationStatus.READ)

    def test_a_next_step_goes_with_its_reply_or_its_chat(self):
        client = APIClient()
        client.force_authenticate(self.user)
        step = next_action("Look up the shuttle times", rounds_capped=False)

        def tell():
            reply = self.reply(next_action=step)
            announce_finished_reply(reply)
            self.assertTrue(waiting_for(self.user).exists())
            return reply

        for path in (
            lambda: f"/api/messages/{tell().pk}/",
            lambda: f"/api/messages/{tell().pk}/next-action/",
            lambda: tell() and f"/api/conversations/{self.chat.conversation_id}/",
        ):
            with self.captureOnCommitCallbacks(execute=True):
                self.assertEqual(client.delete(path()).status_code, 204)
            self.assertFalse(waiting_for(self.user).exists())
