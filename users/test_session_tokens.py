"""
Sessions: a short-lived access token, renewed with a rotating refresh token that
lives only in an HttpOnly cookie.

The frontends renew silently, so these are the behaviours they rely on: signing
in sets the cookie and never shows the token to the page, a renewal retires the
old token without stranding a page that reloads mid-renewal, logout revokes, and
an account that is turned off or deleted cannot renew.
"""

import time
from unittest.mock import patch

from allauth.account.models import EmailAddress
from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase, override_settings
from rest_framework.test import APIClient
from rest_framework_simplejwt.tokens import AccessToken, RefreshToken

from users.api.session_views import ROTATION_GRACE_SECONDS, RotatingRefreshToken
from users.sso import NAME_CLAIM, tokens_for

LOGIN_URL = "/users/api/dj-rest-auth/login/"
REFRESH_URL = "/users/api/dj-rest-auth/token/refresh/"
LOGOUT_URL = "/users/api/dj-rest-auth/logout/"
COOKIE = settings.REST_AUTH["JWT_AUTH_REFRESH_COOKIE"]
LOCMEM_TIME = "django.core.cache.backends.locmem.time.time"


@override_settings(
    CACHES={"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}}
)
class SessionTokenTests(TestCase):
    def setUp(self):
        cache.clear()
        self.user = get_user_model().objects.create_user(
            email="session@example.com",
            password="pass-phrase-1",
            first_name="Ada",
            last_name="Lovelace",
        )
        EmailAddress.objects.create(
            user=self.user, email=self.user.email, verified=True, primary=True
        )
        self.refresh = str(tokens_for(self.user)[0])

    def _post(self, url, token):
        client = APIClient()
        if token:
            client.cookies[COOKIE] = token
        return client.post(url, format="json")

    def _renew(self, token):
        return self._post(REFRESH_URL, token)

    def _after_the_grace(self):
        return patch(LOCMEM_TIME, return_value=time.time() + ROTATION_GRACE_SECONDS + 1)

    def test_login_keeps_the_refresh_token_in_an_httponly_cookie(self):
        response = APIClient().post(
            LOGIN_URL,
            {"email": self.user.email, "password": "pass-phrase-1"},
            format="json",
        )

        self.assertEqual(response.status_code, 200)
        cookie = response.cookies[COOKIE]
        self.assertTrue(cookie["httponly"])
        self.assertEqual(cookie["samesite"], "Strict")
        self.assertEqual(cookie["path"], "/users/api/dj-rest-auth/")
        self.assertNotIn(cookie.value, response.content.decode())
        self.assertEqual(self._renew(cookie.value).status_code, 200)

    def test_login_opens_no_django_session_but_records_the_login(self):
        response = APIClient().post(
            LOGIN_URL,
            {"email": self.user.email, "password": "pass-phrase-1"},
            format="json",
        )

        self.assertNotIn(settings.SESSION_COOKIE_NAME, response.cookies)
        self.user.refresh_from_db()
        self.assertIsNotNone(self.user.last_login)

    def test_a_renewal_counts_as_the_owner_being_active(self):
        self.assertIsNone(self.user.last_login)
        self._renew("not-a-token")
        self.user.refresh_from_db()
        self.assertIsNone(self.user.last_login)

        self._renew(self.refresh)
        self.user.refresh_from_db()
        self.assertIsNotNone(self.user.last_login)

    def test_a_renewal_rotates_the_cookie_and_retires_the_old_token(self):
        renewed = self._renew(self.refresh)

        self.assertEqual(renewed.status_code, 200)
        self.assertNotIn("refresh", renewed.data)
        rotated = renewed.cookies[COOKIE].value
        self.assertNotEqual(rotated, self.refresh)
        with self._after_the_grace():
            self.assertEqual(self._renew(self.refresh).status_code, 401)
            self.assertEqual(self._renew(rotated).status_code, 200)

    def test_a_page_that_reloads_mid_renewal_can_still_renew(self):
        self._renew(self.refresh)

        self.assertEqual(self._renew(self.refresh).status_code, 200)

    def test_a_rotation_landing_during_the_check_does_not_refuse_the_token(self):
        read = cache.get

        def read_then_rotate(key, *args):
            before = read(key, *args)
            RotatingRefreshToken(self.refresh, verify=False).blacklist()
            return before

        with patch("users.api.session_views.cache.get", side_effect=read_then_rotate):
            self.assertEqual(self._renew(self.refresh).status_code, 200)

    def test_renewed_tokens_still_carry_the_name(self):
        renewed = self._renew(self.refresh)

        access = AccessToken(renewed.data["access"])
        refresh = RefreshToken(renewed.cookies[COOKIE].value)
        self.assertEqual(access[NAME_CLAIM], "Ada Lovelace")
        self.assertEqual(refresh[NAME_CLAIM], "Ada Lovelace")

    def test_logout_revokes_at_once_and_clears_the_cookie(self):
        response = self._post(LOGOUT_URL, self.refresh)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.cookies[COOKIE].value, "")
        self.assertEqual(self._renew(self.refresh).status_code, 401)

    def test_a_renewal_without_the_cookie_is_refused(self):
        self.assertEqual(self._renew(None).status_code, 401)

    def test_a_deactivated_or_deleted_account_cannot_renew(self):
        self.user.is_active = False
        self.user.save(update_fields=["is_active"])
        self.assertEqual(self._renew(self.refresh).status_code, 401)

        self.user.delete()
        self.assertEqual(self._renew(self.refresh).status_code, 401)
