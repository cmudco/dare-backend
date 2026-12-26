"""What the browser gets to build its menu."""

from django.contrib.auth import get_user_model
from django.test import TestCase
from rest_framework.test import APIClient

SKILLS_URL = "/api/skills/"


class SkillListTests(TestCase):
    def test_lists_only_what_the_menu_shows_in_its_order(self):
        user = get_user_model().objects.create_user(
            email="skills@example.com", password="x"
        )
        client = APIClient()
        client.force_authenticate(user)

        response = client.get(SKILLS_URL)

        self.assertEqual(response.status_code, 200)
        listed = response.json()
        self.assertEqual(
            [skill["name"] for skill in listed],
            ["visual", "page", "slides", "document"],
        )
        self.assertEqual(
            listed[0],
            {
                "name": "visual",
                "label": "Visual",
                "icon": "chart-column",
                "hint": "In the reply",
            },
        )

    def test_requires_signing_in(self):
        self.assertEqual(APIClient().get(SKILLS_URL).status_code, 401)
