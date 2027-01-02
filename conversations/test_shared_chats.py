import json

from django.contrib.auth import get_user_model
from django.test import TestCase
from rest_framework.test import APIClient

from conversations.constants import SenderType, ToolCallOrigin
from conversations.models import Conversation, Message, MessageToolCall

User = get_user_model()


class SharedChatTests(TestCase):
    def setUp(self):
        self.owner, self.reader = (
            User.objects.create_user(
                email=f"{name}@example.test", password="test-password-123"
            )
            for name in ("owner", "reader")
        )
        self.chat = Conversation.active_objects.create(
            user=self.owner, title="Yosemite trip", is_published=True
        )
        self.url = f"/api/conversations/{self.chat.conversation_id}/"
        self.reader_client = APIClient()
        self.reader_client.force_authenticate(self.reader)

    def test_only_its_owner_can_change_a_published_chat(self):
        for name, client in (
            ("signed in", self.reader_client),
            ("signed out", APIClient()),
        ):
            for method, path, body in (
                ("patch", "", {"title": "Changed"}),
                ("put", "", {"title": "Changed"}),
                ("delete", "", None),
                ("post", "clone/", None),
            ):
                with self.subTest(client=name, method=method, path=path):
                    response = getattr(client, method)(
                        f"{self.url}{path}?shared=true", body, format="json"
                    )
                    self.assertGreaterEqual(response.status_code, 400)

        chat = Conversation.active_objects.get()
        self.assertEqual((chat.pk, chat.title), (self.chat.pk, "Yosemite trip"))

    def test_copying_a_published_chat_takes_an_account(self):
        signed_out = APIClient().post(f"{self.url}fork/")
        signed_in = self.reader_client.post(f"{self.url}fork/")

        self.assertEqual((signed_out.status_code, signed_in.status_code), (401, 201))

    def test_a_published_chat_can_be_listed_and_opened(self):
        listed = self.reader_client.get("/api/conversations/?shared=true")
        opened = self.reader_client.get(self.url)

        self.assertEqual(
            [chat["title"] for chat in listed.data["results"]], ["Yosemite trip"]
        )
        self.assertEqual(opened.data["title"], "Yosemite trip")

    def _chat_with_private_details(self):
        """A chat whose messages hold things its owner did not write for readers."""
        self.chat.access_code = "BIO-101"
        self.chat.save(update_fields=["access_code"])
        Message.active_objects.create(
            conversation=self.chat,
            sender_type=SenderType.PLAYER,
            sender=self.owner.email,
            message="Plan two days in the valley",
            original_message="Plan two days, my knee is bad",
        )
        answer = Message.active_objects.create(
            conversation=self.chat,
            sender_type=SenderType.AI_ASSISTANT,
            message="Day one: the Mist Trail.",
            memory_context_data=[{"text": "Is recovering from surgery"}],
            feedback_text="Too steep for me",
            retrieval_trace={"query": "divorce papers"},
            usage_details=[
                {"round": 1, "input_tokens": 900, "thinking_summary": "A bad hip, so…"}
            ],
        )
        MessageToolCall.objects.create(
            message=answer,
            tool_call_id="call_1",
            tool_name="search_sessions",
            origin=ToolCallOrigin.DARE,
            arguments={"query": "salary talks"},
            result=json.dumps({"transcript": "My salary is confidential"}),
        )
        return ("BIO-101", "knee", "surgery", "steep", "hip", "salary", "divorce")

    def test_readers_see_only_what_the_owner_published(self):
        private = self._chat_with_private_details()
        owner_client = APIClient()
        owner_client.force_authenticate(self.owner)
        messages_url = f"{self.url}messages/"

        for path in ("/api/conversations/?shared=true", self.url, messages_url):
            for client in (self.reader_client, APIClient()):
                with self.subTest(path=path):
                    response = client.get(path)
                    self.assertEqual(response.status_code, 200)
                    for detail in (self.owner.email, *private):
                        self.assertNotIn(detail, response.content.decode())

        read = self.reader_client.get(messages_url).data
        self.assertEqual(
            [message["message"] for message in read],
            ["Plan two days in the valley", "Day one: the Mist Trail."],
        )
        self.assertEqual(read[1]["tool_calls"][0]["tool_name"], "search_sessions")
        self.assertEqual(read[1]["usage_details"], [{"round": 1, "input_tokens": 900}])

        own = "".join(
            owner_client.get(path).content.decode() for path in (self.url, messages_url)
        )
        for detail in (self.owner.email, *private):
            self.assertIn(detail, own)

    def test_a_copy_for_someone_else_leaves_corrections_and_feedback_behind(self):
        self._chat_with_private_details()
        self.assertEqual(self.reader_client.post(f"{self.url}fork/").status_code, 201)

        copied = Message.active_objects.filter(conversation__user=self.reader)
        self.assertEqual(copied.count(), 2)
        self.assertFalse(copied.exclude(original_message=None).exists())
        self.assertFalse(copied.exclude(feedback_text=None).exists())
