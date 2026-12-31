from asgiref.sync import async_to_sync
from django.contrib.auth import get_user_model
from django.test import TransactionTestCase
from rest_framework.test import APIClient

from conversations.models import Conversation
from core.services.llm_helpers import get_prompt
from prompts.models import Prompt, PublishedPrompt
from workflows.models import Workflow

User = get_user_model()


class PromptAccessTests(TransactionTestCase):
    def setUp(self):
        self.author, self.reader = (
            User.objects.create_user(
                email=f"{name}@example.test", password="test-password-123"
            )
            for name in ("author", "reader")
        )
        self.private = self.prompt(self.author, "Private")
        self.library = self.prompt(self.author, "Library")
        PublishedPrompt.objects.create(prompt=self.library)
        self.own = self.prompt(self.reader, "Own")
        self.client = APIClient()
        self.client.force_authenticate(self.reader)

    @staticmethod
    def prompt(user, title):
        return Prompt.active_objects.create(
            user=user, title=title, content=f"{title} text"
        )

    @staticmethod
    def chat(user, prompt, **fields):
        return Conversation.active_objects.create(user=user, prompt=prompt, **fields)

    def test_a_chat_takes_only_own_and_library_prompts(self):
        chat = self.chat(self.reader, None)
        url = f"/api/conversations/{chat.conversation_id}/"
        for prompt, status in (
            (self.own, 200),
            (self.library, 200),
            (self.private, 400),
        ):
            with self.subTest(prompt=prompt.title):
                response = self.client.patch(
                    url, {"prompt_id": prompt.pk}, format="json"
                )
                self.assertEqual(response.status_code, status)
        chat.refresh_from_db()
        self.assertEqual(chat.prompt, self.library)

    def test_a_signed_out_chat_takes_no_saved_prompt(self):
        for prompt in (self.private, self.library):
            response = APIClient().post(
                "/api/conversations/",
                {"prompt_id": prompt.pk, "anonymous_session_id": "visitor"},
                format="json",
            )
            self.assertEqual(response.status_code, 400)

    def test_a_turn_uses_only_the_prompt_attached_to_its_chat(self):
        chat = self.chat(self.reader, self.library)
        text = async_to_sync(get_prompt)

        self.assertEqual(text(self.library.pk, chat), "Library text")
        self.assertEqual(text(self.private.pk, chat), "")
        self.assertEqual(text(self.own.pk, None), "Own text")

    def test_a_fork_gets_its_own_copy_of_the_prompt(self):
        chat = self.chat(self.author, self.private, is_published=True)

        response = self.client.post(f"/api/conversations/{chat.conversation_id}/fork/")

        self.assertEqual(response.status_code, 201)
        fork = Conversation.active_objects.get(user=self.reader)
        self.assertEqual(fork.prompt.user, self.reader)
        self.assertEqual(fork.prompt.content, "Private text")
        self.assertEqual(response.data["prompt"]["id"], fork.prompt_id)

    def test_a_published_chat_hides_its_authors_address(self):
        chat = self.chat(self.author, self.private, is_published=True)

        response = APIClient().get(f"/api/conversations/{chat.conversation_id}/")

        self.assertEqual(response.data["prompt"]["title"], "Private")
        self.assertNotIn(self.author.email, str(response.data["prompt"]))

    def test_workflow_steps_take_only_own_and_library_prompts(self):
        workflow = Workflow.active_objects.create(user=self.reader)
        url = f"/api/workflows/{workflow.pk}/"
        for node_type in ("step", "structuredOutput"):
            for prompt, status in (
                (self.own, 200),
                (self.library, 200),
                (self.private, 400),
            ):
                with self.subTest(node_type=node_type, prompt=prompt.title):
                    node = {
                        "id": node_type,
                        "type": node_type,
                        "position": {"x": 0, "y": 0},
                        "data": {"prompt": prompt.pk},
                    }
                    response = self.client.patch(url, {"nodes": [node]}, format="json")
                    self.assertEqual(response.status_code, status, response.data)
