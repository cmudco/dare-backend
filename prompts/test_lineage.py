from django.contrib.auth import get_user_model
from django.test import TestCase
from rest_framework.test import APIClient

from prompts.models import Prompt


class PromptLineageTests(TestCase):
    """Versions are linked by saving a prompt, never by the request body."""

    def test_deleting_a_prompt_removes_its_own_versions_only(self):
        author, reader = (
            get_user_model().objects.create_user(
                email=f"{name}@example.test", password="test-password-123"
            )
            for name in ("author", "reader")
        )
        elsewhere = Prompt.active_objects.create(
            user=author, title="Trail guide", content="Yosemite"
        )
        client = APIClient()
        client.force_authenticate(reader)

        first = client.post(
            "/api/prompts/",
            {"title": "Mine", "content": "Zion", "parent": elsewhere.pk, "version": 9},
            format="json",
        ).data
        self.assertEqual((first["parent"], first["version"]), (None, 1))
        client.patch(
            f"/api/prompts/{first['id']}/simple-update/",
            {"parent": elsewhere.pk},
            format="json",
        )
        second = client.patch(
            f"/api/prompts/{first['id']}/", {"content": "Zion 2"}, format="json"
        ).data
        self.assertEqual((second["parent"], second["version"]), (first["id"], 2))

        client.delete(f"/api/prompts/{second['id']}/")

        self.assertEqual(list(Prompt.active_objects.all()), [elsewhere])
