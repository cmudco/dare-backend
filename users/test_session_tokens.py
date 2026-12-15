"""
Session tokens: a short-lived access token renewed with a rotating refresh token.

The frontends refresh silently, so these are the behaviours they rely on: a
refresh returns a new pair and retires the old refresh token, logout revokes,
and an account that is turned off cannot renew.
"""

from django.contrib.auth import get_user_model
from django.test import TestCase
from rest_framework.test import APIClient
from rest_framework_simplejwt.tokens import AccessToken, RefreshToken

from users.sso import NAME_CLAIM, tokens_for

REFRESH_URL = "/users/api/dj-rest-auth/token/refresh/"
LOGOUT_URL = "/users/api/dj-rest-auth/logout/"


class SessionTokenTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(
            email="session@example.com",
            password="x",
            first_name="Ada",
            last_name="Lovelace",
        )
        refresh, _ = tokens_for(self.user)
        self.refresh = str(refresh)
        self.client = APIClient()

    def _refresh(self, token):
        return self.client.post(REFRESH_URL, {"refresh": token}, format="json")

    def test_a_refresh_returns_a_new_pair_and_retires_the_old_refresh_token(self):
        renewed = self._refresh(self.refresh)

        self.assertEqual(renewed.status_code, 200)
        self.assertNotEqual(renewed.data["refresh"], self.refresh)
        self.assertEqual(self._refresh(self.refresh).status_code, 401)
        self.assertEqual(self._refresh(renewed.data["refresh"]).status_code, 200)

    def test_renewed_tokens_still_carry_the_name(self):
        renewed = self._refresh(self.refresh).data

        self.assertEqual(AccessToken(renewed["access"])[NAME_CLAIM], "Ada Lovelace")
        self.assertEqual(RefreshToken(renewed["refresh"])[NAME_CLAIM], "Ada Lovelace")

    def test_logout_revokes_the_refresh_token(self):
        access = self._refresh(self.refresh).data
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {access['access']}")

        self.assertEqual(
            self.client.post(
                LOGOUT_URL, {"refresh": access["refresh"]}, format="json"
            ).status_code,
            200,
        )
        self.client.credentials()
        self.assertEqual(self._refresh(access["refresh"]).status_code, 401)

    def test_a_deactivated_account_cannot_renew(self):
        self.user.is_active = False
        self.user.save(update_fields=["is_active"])

        self.assertEqual(self._refresh(self.refresh).status_code, 401)
