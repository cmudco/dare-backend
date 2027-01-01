from unittest.mock import patch

from django.core.cache import cache
from django.test import TestCase, override_settings
from rest_framework.test import APIClient
from rest_framework.throttling import SimpleRateThrottle

from users.models import User

AUTH_URL = "/users/api/dj-rest-auth/"
RATES = {"user": "1000/min", "email": "2/hour"}


@override_settings(
    CACHES={"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}}
)
@patch.object(SimpleRateThrottle, "THROTTLE_RATES", RATES)
class SignInThrottleTests(TestCase):
    def setUp(self):
        cache.clear()

    def post(self, path, email, address="192.0.2.1"):
        body = {"email": email, "password": "wrong"}
        return APIClient().post(
            AUTH_URL + path, body, format="json", REMOTE_ADDR=address
        )

    def test_tries_at_one_account_are_limited(self):
        for path in ("login/", "password/reset/", "registration/resend-email/"):
            with self.subTest(path):
                for email in ("ada@example.com", " ADA@example.com"):
                    self.assertNotEqual(self.post(path, email).status_code, 429)
                blocked = self.post(path, "ada@example.com")
                self.assertContains(blocked, "Try again in 60 min", status_code=429)

    def test_no_spelling_of_the_address_goes_around_the_limit(self):
        for path in ("login", "password/reset", "registration/resend-email"):
            with self.subTest(path):
                # Django only points to the address with the slash.
                response = self.post(path, "ada@example.com")
                self.assertEqual(response.status_code, 301)
                self.assertTrue(response["Location"].endswith(f"{path}/"))

    def test_other_accounts_and_addresses_are_not_affected(self):
        for _ in range(3):
            blocked = self.post("login/", "ada@example.com")
        self.assertEqual(blocked.status_code, 429)
        self.assertEqual(self.post("login/", "grace@example.com").status_code, 400)
        elsewhere = self.post("login/", "ada@example.com", address="192.0.2.2")
        self.assertEqual(elsewhere.status_code, 400)

    @patch.dict(RATES, user="2/min")
    def test_each_user_has_their_own_api_limit(self):
        def get(user):
            client = APIClient()
            client.force_authenticate(user)
            return client.get("/users/api/stats/").status_code

        ada, grace = (
            User.objects.create_user(email=f"{name}@example.com", password="pw")
            for name in ("ada", "grace")
        )
        self.assertEqual([get(ada) for _ in range(3)], [200, 200, 429])
        self.assertEqual(get(grace), 200)
