"""A service is connected only to the account of the person who started it."""

from unittest.mock import AsyncMock, patch
from urllib.parse import parse_qs, urlsplit

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from mcp.constants import MCPAuthType, MCPServerReview
from mcp.models import MCPServer, UserMCPConnection
from mcp.services.oauth_service import MCPOAuthToken, mcp_oauth_service

LOCAL_CACHE = {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}}
COMPLETE_URL = "/mcp/api/oauth/complete/"


@override_settings(CACHES=LOCAL_CACHE)
class ConnectServiceTests(TestCase):
    def setUp(self):
        self.server = MCPServer.all_objects.create(
            name="Trail Log",
            slug="trail-log",
            auth_type=MCPAuthType.OAUTH2,
            review_status=MCPServerReview.APPROVED,
            oauth_authorize_url="https://trails.example/authorize",
            oauth_token_url="https://trails.example/token",
            oauth_client_id="dare",
        )
        token = MCPOAuthToken(
            access_token="access",
            refresh_token="",
            expires_in=0,
            token_type="Bearer",
            scope="",
        )
        exchange = patch.object(
            mcp_oauth_service, "exchange_code", AsyncMock(return_value=token)
        )
        self.exchange_code = exchange.start()
        self.addCleanup(exchange.stop)

    def client_for(self, name):
        user = get_user_model().objects.create_user(
            email=f"{name}@example.com", password="x"
        )
        client = APIClient()
        client.force_authenticate(user)
        return client, user

    def start(self, client):
        response = client.post(f"/mcp/api/servers/{self.server.slug}/oauth/start/")
        self.assertEqual(response.status_code, 200, response.data)
        return response.data["state"]

    def test_only_the_person_who_started_it_can_finish(self):
        starter, user = self.client_for("starter")
        someone_else, _ = self.client_for("someone-else")
        answer = {"code": "consent", "state": self.start(starter)}

        for client, expected in (
            (APIClient(), 401),
            (someone_else, 400),
            (starter, 200),
            (starter, 400),
        ):
            with self.subTest(expected=expected):
                response = client.post(COMPLETE_URL, answer, format="json")
                self.assertEqual(response.status_code, expected)

        self.assertEqual(UserMCPConnection.all_objects.get().user, user)
        self.exchange_code.assert_awaited_once()

    def test_the_providers_link_alone_connects_nothing(self):
        starter, _ = self.client_for("starter")
        answer = {"code": "consent", "state": self.start(starter)}

        response = APIClient().get("/mcp/api/oauth/callback/", answer)

        landing = urlsplit(response["Location"])
        self.assertEqual(landing.path, "/mcp/callback")
        self.assertEqual(
            parse_qs(landing.query), {key: [value] for key, value in answer.items()}
        )
        self.assertFalse(UserMCPConnection.all_objects.exists())
