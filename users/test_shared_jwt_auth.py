"""
JWT sessions, and the key this project shares with Research Tools.

Both products sign with the same key and name the user by email rather than
primary key: Research Tools' sign-in page swaps a token from here for one of its
own, and builds the account from its claims. The audience stamp keeps the two
apart everywhere else, so a token issued for Research Tools is not a session
here, and one leaked from either product opens only that product.

This project never creates an account from a token: an account here is granted
wallet credit through an access-code group, so it stays behind the normal signup.
"""

import os
import subprocess
import sys
from datetime import timedelta
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import jwt
import socketio
from asgiref.sync import async_to_sync
from django.conf import settings
from django.contrib.auth import get_user_model
from django.test import SimpleTestCase, TestCase, override_settings
from django.utils import timezone
from rest_framework.exceptions import AuthenticationFailed
from rest_framework.test import APIRequestFactory
from rest_framework_simplejwt import settings as jwt_settings
from rest_framework_simplejwt import state
from rest_framework_simplejwt.authentication import JWTAuthentication
from rest_framework_simplejwt.backends import TokenBackend
from rest_framework_simplejwt.exceptions import InvalidToken

from assistant.namespace import AssistantNamespace
from conversations.namespaces.chat import ChatNamespace
from conversations.namespaces.workflow import WorkflowNamespace
from users.sso import tokens_for

User = get_user_model()

# Deliberately not SECRET_KEY, which also seeds password-reset tokens --
# sharing that would let either product forge reset links for the other.
SSO_KEY = "shared-sso-key-for-tests-only"
OTHER_KEY = "a-key-neither-product-uses"

DARE = settings.SIMPLE_JWT["AUDIENCE"]

SIMPLE_JWT = {
    "SIGNING_KEY": SSO_KEY,
    "AUDIENCE": DARE,
    "ALGORITHM": "HS256",
    "USER_ID_FIELD": "email",
    "USER_ID_CLAIM": "email",
    "LEEWAY": timedelta(seconds=10),
    "AUTH_HEADER_TYPES": ("Bearer",),
    "ACCESS_TOKEN_LIFETIME": timedelta(hours=12),
    "REFRESH_TOKEN_LIFETIME": timedelta(days=1),
}


def signed_token(
    email,
    *,
    audience=DARE,
    name="Ada Lovelace",
    lifetime=timedelta(minutes=5),
    key=SSO_KEY,
):
    """An access token signed with the shared key; ``audience=None`` leaves it
    unstamped, as Research Tools' tokens are today."""
    now = timezone.now()
    claims = {
        "token_type": "access",
        "email": email,
        "name": name,
        "iat": int(now.timestamp()),
        "exp": int((now + lifetime).timestamp()),
        "jti": uuid4().hex,
    }
    if audience:
        claims["aud"] = audience
    return jwt.encode(claims, key, algorithm="HS256")


class SharedKeyTestCase(TestCase):
    """Signs and verifies with the shared test key, whatever ran first.

    simplejwt builds its token backend once per process, from the settings in
    force at that moment, so overriding SIMPLE_JWT alone only works when these
    tests happen to run before anything else issues a token.
    """

    def setUp(self):
        super().setUp()
        # Read at setUp: overriding SIMPLE_JWT replaces the module's api_settings.
        api_settings = jwt_settings.api_settings
        backend = TokenBackend(
            api_settings.ALGORITHM,
            api_settings.SIGNING_KEY,
            api_settings.VERIFYING_KEY,
            api_settings.AUDIENCE,
            api_settings.ISSUER,
            api_settings.JWK_URL,
            api_settings.LEEWAY,
            api_settings.JSON_ENCODER,
        )
        patcher = patch.object(state, "token_backend", backend)
        patcher.start()
        self.addCleanup(patcher.stop)


def authenticate(token):
    request = APIRequestFactory().get("/", HTTP_AUTHORIZATION=f"Bearer {token}")
    return JWTAuthentication().authenticate(request)


@override_settings(SIMPLE_JWT=SIMPLE_JWT)
class SessionTokenTests(SharedKeyTestCase):
    """Only a token stamped for this project is a session here."""

    def test_a_token_stamped_for_dare_authenticates_its_user(self):
        User.objects.create(email="ada@example.com")
        user, _ = authenticate(signed_token("ada@example.com"))
        self.assertEqual(user.email, "ada@example.com")

    def test_a_research_tools_token_is_refused(self):
        User.objects.create(email="ada@example.com")
        for audience in (None, "research-tools"):
            with self.subTest(audience=audience), self.assertRaises(InvalidToken):
                authenticate(signed_token("ada@example.com", audience=audience))

    def test_an_unknown_email_is_rejected(self):
        """
        The asymmetry that matters. Creating a user here grants wallet credit
        through the access-code group, so a token alone must not be able to.
        """
        with self.assertRaises(AuthenticationFailed):
            authenticate(signed_token("stranger@example.com"))

    def test_an_unknown_email_creates_no_account(self):
        with self.assertRaises(AuthenticationFailed):
            authenticate(signed_token("stranger@example.com"))
        self.assertFalse(User.objects.filter(email="stranger@example.com").exists())

    def test_a_token_signed_with_another_key_is_rejected(self):
        User.objects.create(email="ada@example.com")
        with self.assertRaises(InvalidToken):
            authenticate(signed_token("ada@example.com", key=OTHER_KEY))

    def test_an_expired_token_is_rejected(self):
        User.objects.create(email="ada@example.com")
        with self.assertRaises(InvalidToken):
            authenticate(
                signed_token("ada@example.com", lifetime=timedelta(minutes=-5))
            )

    def test_a_disabled_account_is_rejected(self):
        User.objects.create(email="ada@example.com", is_active=False)
        with self.assertRaises(AuthenticationFailed):
            authenticate(signed_token("ada@example.com"))


@override_settings(SIMPLE_JWT=SIMPLE_JWT)
class IssuedTokenClaimTests(SharedKeyTestCase):
    """
    What this project puts in a token, so Research Tools' sign-in page can act on it.

    The email identifies the person. The name is there because a user arriving
    at Research Tools for the first time has no account, and it is built from
    these claims -- without a name they land with a blank one. The audience says
    the token is a DARE session.
    """

    def setUp(self):
        super().setUp()
        self.user = User.objects.create(
            email="ada@example.com", first_name="Ada", last_name="Lovelace"
        )

    def _claims(self, token):
        return jwt.decode(str(token), SSO_KEY, algorithms=["HS256"], audience=DARE)

    def test_the_identity_claim_is_the_email(self):
        from users.sso import tokens_for

        refresh, access = tokens_for(self.user)
        self.assertEqual(self._claims(access)["email"], "ada@example.com")

    def test_every_issued_token_is_stamped_for_dare(self):
        from dj_rest_auth.utils import jwt_encode

        refresh, access = tokens_for(self.user)
        login_access, _ = jwt_encode(self.user)
        for token in (access, refresh, refresh.access_token, login_access):
            self.assertEqual(self._claims(token)["aud"], DARE)

    def test_the_name_travels_with_the_token(self):
        from users.sso import tokens_for

        refresh, access = tokens_for(self.user)
        self.assertEqual(self._claims(access)["name"], "Ada Lovelace")

    def test_the_refresh_token_carries_the_name_too(self):
        """
        A refreshed access token is derived from the refresh token, so a claim
        missing there would quietly disappear the first time a session renews.
        """
        from users.sso import tokens_for

        refresh, _access = tokens_for(self.user)
        self.assertEqual(self._claims(refresh)["name"], "Ada Lovelace")

    def test_a_refreshed_access_token_still_carries_the_name(self):
        from users.sso import tokens_for

        refresh, _access = tokens_for(self.user)
        self.assertEqual(self._claims(refresh.access_token)["name"], "Ada Lovelace")

    def test_a_user_with_no_name_gets_an_empty_claim(self):
        from users.sso import tokens_for

        nameless = User.objects.create(email="nobody@example.com")
        _refresh, access = tokens_for(nameless)
        self.assertEqual(self._claims(access)["name"], "")

    def test_the_login_endpoint_issues_a_token_carrying_the_name(self):
        """
        Login goes through dj-rest-auth, not this project's own code, so the
        claim has to be attached where dj-rest-auth looks for it.
        """
        from dj_rest_auth.utils import jwt_encode

        access, _refresh = jwt_encode(self.user)
        self.assertEqual(self._claims(access)["name"], "Ada Lovelace")
        self.assertEqual(self._claims(access)["email"], "ada@example.com")


@override_settings(SIMPLE_JWT=SIMPLE_JWT)
class SocketTokenTests(SharedKeyTestCase):
    """Socket.IO handshakes accept exactly the tokens the REST API accepts."""

    def setUp(self):
        super().setUp()
        self.user = User.objects.create(email="ada@example.com", first_name="Ada")
        self.access = str(tokens_for(self.user)[1])

    def _connect(self, namespace, token):
        with patch("conversations.namespaces.chat.sio.enter_room", AsyncMock()):
            return async_to_sync(namespace.on_connect)("sid", {}, {"token": token})

    def test_a_login_token_opens_every_socket_namespace(self):
        for namespace_class in (ChatNamespace, WorkflowNamespace, AssistantNamespace):
            namespace = namespace_class()
            self.assertTrue(self._connect(namespace, self.access), namespace_class)

    def test_a_token_signed_with_another_key_is_refused(self):
        forged = signed_token(self.user.email, key=OTHER_KEY)
        with self.assertRaises(socketio.exceptions.ConnectionRefusedError):
            self._connect(ChatNamespace(), forged)

    def test_a_research_tools_token_is_refused(self):
        foreign = signed_token(self.user.email, audience=None)
        with self.assertRaises(socketio.exceptions.ConnectionRefusedError):
            self._connect(ChatNamespace(), foreign)


class SigningKeyTests(SimpleTestCase):
    """With an empty or short key anyone could sign a token for any email."""

    def _load_config(self, key, **overrides):
        env = {**os.environ, "SSO_JWT_KEY": key, **overrides}
        return subprocess.run(
            [sys.executable, "-c", "import config.env"],
            cwd=settings.BASE_DIR,
            env=env,
            capture_output=True,
            text=True,
        )

    def test_an_empty_or_short_key_stops_the_app(self):
        for key in ("", "x" * 31):
            with self.subTest(length=len(key)):
                result = self._load_config(key)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("SSO_JWT_KEY must be at least 32", result.stderr)

    def test_a_long_enough_key_loads(self):
        self.assertEqual(self._load_config("k" * 32).returncode, 0)

    def test_a_lifetime_below_one_stops_the_app_and_names_the_setting(self):
        for name in ("JWT_ACCESS_TOKEN_MINUTES", "JWT_REFRESH_TOKEN_DAYS"):
            for value in ("0", "-5"):
                with self.subTest(name=name, value=value):
                    result = self._load_config("k" * 32, **{name: value})
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn(f"{name} must be at least 1", result.stderr)
