from django.contrib.auth import get_user_model
from django.test import TestCase
from rest_framework.test import APIClient

from conversations.models import Conversation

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
