from django.contrib.auth import get_user_model
from django.test import TestCase
from rest_framework.test import APIClient

from conversations.constants import SenderType
from conversations.models import Conversation, Message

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

    def test_readers_do_not_learn_who_the_owner_is_or_what_dare_remembers(self):
        self.chat.access_code = "BIO-101"
        self.chat.save(update_fields=["access_code"])
        Message.active_objects.create(
            conversation=self.chat,
            sender_type=SenderType.PLAYER,
            sender=self.owner.email,
            message="Plan two days in the valley",
            memory_context_data=[{"text": "Is recovering from surgery"}],
        )
        owner_client = APIClient()
        owner_client.force_authenticate(self.owner)
        secrets = (self.owner.email, "BIO-101", "surgery")

        for path in (
            "/api/conversations/?shared=true",
            self.url,
            f"{self.url}messages/",
        ):
            for client in (self.reader_client, APIClient()):
                with self.subTest(path=path):
                    response = client.get(path)
                    self.assertEqual(response.status_code, 200)
                    for secret in secrets:
                        self.assertNotIn(secret, response.content.decode())

        self.assertEqual(owner_client.get(self.url).data["access_code"], "BIO-101")
        own = owner_client.get(f"{self.url}messages/").content.decode()
        self.assertIn("Plan two days", own)
        self.assertIn("surgery", own)
