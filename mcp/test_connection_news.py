from unittest.mock import AsyncMock, patch

from asgiref.sync import sync_to_async
from django.test import TransactionTestCase

from mcp.constants import MCPAuthType, MCPServerReview
from mcp.models import MCPServer, UserMCPConnection
from mcp.services.connection_news import connection_changed
from mcp.services.mcp_client import (
    MCPAuthError,
    MCPConnectionError,
    MCPTimeoutError,
)
from mcp.services.mcp_manager import mcp_manager
from mcp.services.mcp_tool_executor import MCPToolExecutor, MCPToolExecutorError
from notifications.models import Notification
from users.models import User


class SignedOutNewsTests(TransactionTestCase):
    def setUp(self):
        self.user = User.objects.create_user(email="mcp@example.test", password="x")
        self.server = MCPServer.active_objects.create(
            name="Library",
            slug="library",
            auth_type=MCPAuthType.NONE,
            review_status=MCPServerReview.APPROVED,
        )
        self.connection = UserMCPConnection.all_objects.create(
            user=self.user, server=self.server
        )
        # Transactions commit here, and this must not reach a running server.
        publish = patch("notifications.services.publish")
        publish.start()
        self.addCleanup(publish.stop)

    async def news_after(self, error):
        with patch.object(
            mcp_manager, "get_available_tools", AsyncMock(side_effect=error)
        ):
            tools = await MCPToolExecutor().get_tools_for_server_ids(
                self.user, [self.server.pk]
            )
        self.assertEqual(tools, [])
        return await Notification.objects.acount()

    async def test_a_rejected_sign_in_is_said_once_until_the_user_connects_again(self):
        rejected = MCPAuthError("rejected")
        self.assertEqual(await self.news_after(rejected), 1)
        told = await Notification.objects.aget()
        self.assertEqual(told.title, "Library signed you out")
        self.assertEqual(await self.news_after(rejected), 1)
        await self.connection.asave()
        self.assertEqual(await self.news_after(rejected), 2)
        await sync_to_async(connection_changed)(self.connection)
        self.assertFalse(await Notification.objects.filter(status="unread").aexists())

    async def test_a_service_that_is_down_is_said_once_a_day(self):
        self.assertEqual(await self.news_after(MCPTimeoutError("slow")), 1)
        self.assertEqual(await self.news_after(MCPConnectionError("down")), 1)
        told = await Notification.objects.aget()
        self.assertEqual(told.title, "Library didn't answer")

    async def test_a_rejected_call_is_news_too(self):
        client = AsyncMock()
        client.call_tool.side_effect = MCPAuthError("rejected")
        with (
            patch.object(mcp_manager, "_build_client", AsyncMock(return_value=client)),
            self.assertRaises(MCPToolExecutorError),
        ):
            await MCPToolExecutor().execute_tool_call(
                self.user, "library", "search", {}
            )
        self.assertEqual(await Notification.objects.acount(), 1)
