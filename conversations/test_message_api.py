from django.test import TestCase
from rest_framework.test import APIClient

from conversations.constants import SenderType
from conversations.models import Conversation, Message
from users.models import User


class MessageApiTests(TestCase):
    """Only the live chat writes messages; REST takes a reaction or a delete."""

    def setUp(self):
        self.user, self.other = (
            User.objects.create_user(email=f"{name}@example.test", password="test-only")
            for name in ("writer", "other")
        )
        self.chat = Conversation.active_objects.create(user=self.user)
        self.others_chat = Conversation.active_objects.create(user=self.other)
        self.reply = Message.active_objects.create(
            conversation=self.chat,
            sender_type=SenderType.AI_ASSISTANT,
            message="Zion is in Utah.",
        )
        self.url = f"/api/messages/{self.reply.pk}/"
        self.client = APIClient()
        self.client.force_authenticate(self.user)

    def test_messages_cannot_be_created(self):
        for chat in (self.others_chat, self.chat):
            response = self.client.post(
                "/api/messages/",
                {"conversation": chat.pk, "senderType": 1, "message": "Planted"},
                format="json",
            )

            self.assertEqual(response.status_code, 405)
        self.assertEqual(Message._base_manager.count(), 1)

    def test_an_update_changes_the_reaction_and_nothing_else(self):
        response = self.client.patch(
            self.url,
            {
                "feedbackType": "like",
                "feedbackText": "Correct",
                "conversation": self.others_chat.pk,
                "message": "Zion is in Ohio.",
                "senderType": SenderType.PLAYER,
                "isEdited": True,
            },
            format="json",
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["feedbackType"], "like")
        self.reply.refresh_from_db()
        self.assertEqual(self.reply.feedback_text, "Correct")
        self.assertEqual(self.reply.conversation, self.chat)
        self.assertEqual(self.reply.message, "Zion is in Utah.")
        self.assertEqual(self.reply.sender_type, SenderType.AI_ASSISTANT)
        self.assertFalse(self.reply.is_edited)

    def test_another_users_message_is_not_found(self):
        self.client.force_authenticate(self.other)

        for response in (
            self.client.get(self.url),
            self.client.patch(self.url, {"feedbackType": "like"}, format="json"),
            self.client.post(f"{self.url}soft-delete/"),
            self.client.delete(self.url),
        ):
            self.assertEqual(response.status_code, 404)
        self.reply.refresh_from_db()
        self.assertFalse(self.reply.is_deleted)

    def test_the_owner_can_delete_a_message(self):
        response = self.client.post(f"{self.url}soft-delete/")

        self.assertEqual(response.status_code, 200)
        self.reply = Message._base_manager.get(pk=self.reply.pk)
        self.assertTrue(self.reply.is_deleted)
