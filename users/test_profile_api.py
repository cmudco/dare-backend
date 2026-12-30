from django.contrib.auth import get_user_model
from django.test import TestCase
from rest_framework.test import APIClient

URL = "/users/api/dj-rest-auth/user/"


class ProfileTests(TestCase):
    def test_a_user_edits_their_profile_but_not_their_identity(self):
        user = get_user_model().objects.create_user(
            email="ranger@example.test", password="test-password-123"
        )
        client = APIClient()
        client.force_authenticate(user)

        response = client.patch(
            URL,
            {"industry": "Parks", "email": "other@example.test", "is_active": False},
            format="json",
        )

        self.assertEqual(response.status_code, 200)
        user.refresh_from_db()
        self.assertEqual(
            (user.industry, user.email, user.is_active),
            ("Parks", "ranger@example.test", True),
        )
