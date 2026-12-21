from unittest.mock import AsyncMock, Mock, patch

import httpx
from asgiref.sync import async_to_sync
from django.contrib.auth import get_user_model
from django.contrib.auth.models import AnonymousUser
from django.test import SimpleTestCase, TestCase
from rest_framework.test import APIClient

from mcp.constants import MCPAuthType, MCPServerReview, MCPTransport
from mcp.models import MCPServer, UserMCPConnection
from mcp.services.artifact_bridge import _fetch_pdf
from mcp.services.client_dtos import MCPConnectionConfig
from mcp.services.mcp_client import MCPConnectionError
from mcp.services.mcp_gateway import list_user_tools
from mcp.services.mcp_tool_executor import MCPToolExecutor
from mcp.services.oauth_service import MCPOAuthError, mcp_oauth_service
from mcp.services.public_http import NonPublicAddress
from mcp.services.server_access import visible_servers
from mcp.services.streamable_http_client import StreamableHTTPMCPClient
from users.constants import RoleChoice

PUBLIC_ADDRESS = "93.184.215.14"
SERVERS = "/mcp/api/servers/"


def _resolves_by_host(hosts):
    def getaddrinfo(host, port, *args, **kwargs):
        return [(2, 1, 6, "", (hosts.get(host, PUBLIC_ADDRESS), 443))]

    return patch("mcp.services.public_http.socket.getaddrinfo", side_effect=getaddrinfo)


def _new_server(**fields):
    return {
        "name": "Lab Tools",
        "slug": "lab-tools",
        "transport": MCPTransport.STREAMABLE_HTTP,
        "auth_type": MCPAuthType.NONE,
        "remote_url": "https://mcp.example.org/mcp",
        **fields,
    }


class ServerReviewTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        users = get_user_model().objects
        cls.creator = users.create_user(
            email="mcp-creator@example.com",
            password="x",
            platform_role=RoleChoice.RESEARCHER,
        )
        cls.other = users.create_user(
            email="mcp-other@example.com",
            password="x",
            platform_role=RoleChoice.RESEARCHER,
        )
        cls.reviewer = users.create_user(
            email="mcp-reviewer@example.com",
            password="x",
            platform_role=RoleChoice.SUPERVISOR,
        )

    def _as(self, user):
        client = APIClient()
        client.force_authenticate(user)
        return client

    def _create(self, user=None, **fields):
        with _resolves_by_host({}):
            return self._as(user or self.creator).post(
                SERVERS, _new_server(**fields), format="json"
            )

    def _listed_slugs(self, user):
        response = self._as(user).get(SERVERS)
        self.assertEqual(response.status_code, 200)
        rows = response.data["results"] if "results" in response.data else response.data
        return {row["slug"] for row in rows}

    def test_a_new_server_is_shown_only_to_its_creator_and_reviewers(self):
        response = self._create()

        self.assertEqual(response.status_code, 201)
        server = MCPServer.active_objects.get(slug="lab-tools")
        self.assertEqual(server.created_by, self.creator)
        self.assertEqual(server.review_status, MCPServerReview.PENDING)
        self.assertIn("lab-tools", self._listed_slugs(self.creator))
        self.assertIn("lab-tools", self._listed_slugs(self.reviewer))
        self.assertNotIn("lab-tools", self._listed_slugs(self.other))
        self.assertEqual(
            self._as(self.other).get(f"{SERVERS}lab-tools/").status_code, 404
        )

    def test_another_user_cannot_connect_to_a_pending_server(self):
        self._create()

        response = self._as(self.other).post(
            "/mcp/api/connections/",
            {"server_slug": "lab-tools", "credentials": {}},
            format="json",
        )

        self.assertEqual(response.status_code, 400)
        self.assertFalse(UserMCPConnection.all_objects.filter(user=self.other).exists())

    def test_a_reviewer_approves_a_server_for_everyone(self):
        self._create()

        approved = self._as(self.reviewer).post(f"{SERVERS}lab-tools/approve/")

        self.assertEqual(approved.status_code, 200)
        self.assertEqual(approved.data["review_status"], MCPServerReview.APPROVED)
        self.assertIn("lab-tools", self._listed_slugs(self.other))

    def test_only_a_reviewer_can_approve(self):
        self._create()

        for user in (self.creator, self.other):
            with self.subTest(user=user.email):
                response = self._as(user).post(f"{SERVERS}lab-tools/approve/")
                self.assertEqual(response.status_code, 403)
        self.assertEqual(
            MCPServer.active_objects.get(slug="lab-tools").review_status,
            MCPServerReview.PENDING,
        )

    def test_a_server_a_reviewer_adds_is_approved_at_once(self):
        self._create(user=self.reviewer)

        self.assertIn("lab-tools", self._listed_slugs(self.other))

    def test_server_and_oauth_addresses_must_be_public(self):
        hosts = {"mcp.internal": "10.0.0.5", "auth.internal": "127.0.0.1"}
        for fields in (
            {"remote_url": "https://mcp.internal/mcp"},
            {
                "auth_type": MCPAuthType.OAUTH2,
                "oauth_registration_url": "https://auth.internal/register",
            },
        ):
            with self.subTest(fields=fields), _resolves_by_host(hosts):
                response = self._as(self.creator).post(
                    SERVERS, _new_server(**fields), format="json"
                )
                self.assertEqual(response.status_code, 400)
        self.assertFalse(MCPServer.all_objects.filter(slug="lab-tools").exists())

    def test_a_pending_server_never_runs_for_another_user(self):
        self._create()
        server = MCPServer.active_objects.get(slug="lab-tools")
        for user in (self.creator, self.other):
            UserMCPConnection.active_objects.create(user=user, server=server)
        tools = [{"name": "lookup", "description": "", "inputSchema": {}}]
        executor = MCPToolExecutor()

        with patch(
            "mcp.services.mcp_tool_executor.mcp_manager.get_available_tools",
            AsyncMock(return_value=tools),
        ):
            for_creator = async_to_sync(executor.get_tools_for_server_ids)(
                self.creator, [server.id]
            )
            for_other = async_to_sync(executor.get_tools_for_server_ids)(
                self.other, [server.id]
            )

        self.assertEqual(len(for_creator), 1)
        self.assertEqual(for_other, [])

    def test_a_connection_ends_with_its_owners_access_to_the_server(self):
        self._create()
        server = MCPServer.active_objects.get(slug="lab-tools")
        UserMCPConnection.active_objects.create(
            user=self.reviewer,
            server=server,
            cached_tools=[{"name": "lookup", "inputSchema": {}}],
        )
        project = Mock(enabled_tools=["lab-tools"])
        connection = "/mcp/api/connections/lab-tools/"
        run = {"tool_name": "lookup", "arguments": {}}

        def reach(user):
            with patch(
                "mcp.api.views.mcp_manager.call_tool", AsyncMock(return_value={})
            ) as call_tool:
                statuses = (
                    self._as(user).get(connection).status_code,
                    self._as(user)
                    .post(f"{connection}execute/", run, format="json")
                    .status_code,
                )
            names = {tool["name"] for tool in list_user_tools(user, project)}
            return statuses, call_tool.await_count, "lab-tools__lookup" in names

        self.assertEqual(reach(self.reviewer), ((200, 200), 1, True))
        self.reviewer.platform_role = RoleChoice.RESEARCHER
        self.reviewer.save(update_fields=["platform_role"])
        self.assertEqual(reach(self.reviewer), ((404, 404), 0, False))

    def test_visitors_who_are_not_signed_in_can_chat_but_see_no_servers(self):
        client = APIClient()

        created = client.post(
            "/api/conversations/",
            {"title": "Visitor", "anonymous_session_id": "visitor-1", "bot_id": 1},
            format="json",
        )
        shared = client.get("/api/conversations/?shared=true")

        self.assertEqual(created.status_code, 201)
        self.assertEqual(shared.status_code, 200)
        self.assertFalse(visible_servers(AnonymousUser()).exists())


def _refuse_any_request():
    return patch.object(
        httpx.AsyncHTTPTransport,
        "handle_async_request",
        side_effect=AssertionError("a request left DARE"),
    )


class OutboundAddressTests(SimpleTestCase):
    def test_a_remote_server_on_a_private_address_is_never_contacted(self):
        client = StreamableHTTPMCPClient(
            "https://mcp.example.org/mcp", MCPConnectionConfig(timeout=5)
        )
        with _resolves_by_host({"mcp.example.org": "10.0.0.5"}), _refuse_any_request():
            with self.assertRaises(MCPConnectionError):
                async_to_sync(client.list_tools)()

    def test_an_oauth_token_endpoint_on_a_private_address_is_never_contacted(self):
        server = MCPServer(
            slug="lab-tools",
            oauth_authorize_url="https://auth.example.org/authorize",
            oauth_token_url="https://auth.example.org/token",
            oauth_client_id="dare",
        )
        with _resolves_by_host(
            {"auth.example.org": "169.254.169.254"}
        ), _refuse_any_request():
            with self.assertRaises(MCPOAuthError):
                async_to_sync(mcp_oauth_service.refresh_access_token)(server, "r")

    def test_a_result_pdf_on_a_private_address_is_never_downloaded(self):
        server = MCPServer(remote_url="https://mcp.example.org/mcp")
        with _resolves_by_host({"mcp.example.org": "10.0.0.5"}), _refuse_any_request():
            with self.assertRaises(NonPublicAddress):
                async_to_sync(_fetch_pdf)("https://mcp.example.org/a.pdf", server)

    def test_a_first_party_server_may_return_a_pdf_from_dares_own_network(self):
        server = MCPServer(
            remote_url="http://127.0.0.1:8090/mcp", public_network_only=False
        )
        pdf = httpx.Response(
            200, headers={"content-type": "application/pdf"}, content=b"%PDF-1.4"
        )
        with patch.object(
            httpx.AsyncHTTPTransport, "handle_async_request", return_value=pdf
        ):
            data = async_to_sync(_fetch_pdf)("http://127.0.0.1:8090/a.pdf", server)

        self.assertEqual(data, b"%PDF-1.4")

    def test_a_first_party_server_may_use_dares_own_network(self):
        sent = []

        async def handle(request):
            sent.append(request.url.host)
            return httpx.Response(
                200, json={"jsonrpc": "2.0", "id": 1, "result": {"tools": []}}
            )

        client = StreamableHTTPMCPClient(
            "http://127.0.0.1:8090/mcp",
            MCPConnectionConfig(timeout=5, public_network_only=False),
        )
        with patch.object(
            httpx.AsyncHTTPTransport, "handle_async_request", side_effect=handle
        ):
            async_to_sync(client._send_request)("tools/list")

        self.assertEqual(sent, ["127.0.0.1"])
