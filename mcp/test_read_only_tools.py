from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from django.test import SimpleTestCase

from mcp.services.mcp_client import MCPConnectionError
from mcp.services.mcp_manager import mcp_manager
from mcp.services.mcp_tool_executor import MCPToolExecutor


class ReadOnlyToolTests(SimpleTestCase):
    """Only a tool known to change nothing may run in a panel or council."""

    async def _is_read_only(self, *, trusted=False, connected=True, tools=()):
        executor = MCPToolExecutor()
        executor._get_server_by_slug = AsyncMock(
            return_value=SimpleNamespace(slug="slack", read_only=trusted)
        )
        executor._get_user_connection = AsyncMock(
            return_value=SimpleNamespace() if connected else None
        )
        executor._get_connection_credentials = AsyncMock(return_value={})
        listing = (
            {"side_effect": tools}
            if isinstance(tools, Exception)
            else {"return_value": list(tools)}
        )
        with patch.object(mcp_manager, "get_available_tools", AsyncMock(**listing)):
            return await executor.is_read_only(object(), "slack", "search")

    async def test_a_read_only_label_or_a_trusted_server_is_enough(self):
        self.assertTrue(
            await self._is_read_only(
                tools=[{"name": "search", "annotations": {"readOnlyHint": True}}]
            )
        )
        self.assertTrue(await self._is_read_only(trusted=True, connected=False))

    async def test_anything_else_is_not(self):
        for tools in (
            [],
            [{"name": "search"}],
            [{"name": "search", "annotations": None}],
            [{"name": "search", "annotations": {"readOnlyHint": False}}],
            [{"name": "search", "annotations": {"readOnlyHint": "true"}}],
            [{"name": "post", "annotations": {"readOnlyHint": True}}],
            MCPConnectionError("unreachable"),
        ):
            with self.subTest(tools=tools):
                self.assertFalse(await self._is_read_only(tools=tools))
        self.assertFalse(await self._is_read_only(connected=False))
