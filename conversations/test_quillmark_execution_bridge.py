from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from django.test import SimpleTestCase

from conversations.services.tool_execution_service import ToolExecutionService
from core.services.dtos import ToolCallRequest
from core.services.tool_loop.binding import ArtifactHost
from core.services.tool_loop.policy import RunFreely
from mcp.services.artifact_bridge import BridgeResult, BridgeStatus


def _chat_ctx():
    message = SimpleNamespace()
    conversation = SimpleNamespace()
    return SimpleNamespace(
        user=SimpleNamespace(),
        message=message,
        conversation=conversation,
        send_callback=AsyncMock(),
        artifact_host=ArtifactHost(message=message, conversation=conversation),
        after_hosted_tool=False,
        earlier_calls=(),
        held_tools={},
    )


class QuillmarkExecutionBridgeTests(SimpleTestCase):
    async def test_pdf_result_is_bridged_and_internal_url_is_removed(self):
        service = ToolExecutionService()
        raw_result = {
            "content": [
                {
                    "type": "resource_link",
                    "uri": "http://quillmark-mcp:8080/artifacts/internal.pdf",
                    "mimeType": "application/pdf",
                }
            ],
            "structuredContent": {
                "url": "http://quillmark-mcp:8080/artifacts/internal.pdf",
                "mimeType": "application/pdf",
            },
        }
        bridged = {
            "artifact_id": 42,
            "title": "FY27 Memo",
            "filename": "fy27-memo.pdf",
            "version": 1,
        }
        ctx = _chat_ctx()

        with (
            patch(
                "conversations.services.tool_execution_service."
                "mcp_tool_executor.execute_tool_call",
                new=AsyncMock(return_value=raw_result),
            ),
            patch(
                "conversations.services.tool_execution_service."
                "maybe_create_pdf_artifact",
                new=AsyncMock(
                    return_value=BridgeResult(BridgeStatus.CREATED, artifact=bridged)
                ),
            ) as bridge_mock,
        ):
            result, content, is_error = await service._execute_mcp(
                "quillmark",
                "create_document",
                {"content": "memo source"},
                ctx,
            )

        self.assertFalse(is_error)
        self.assertNotIn("quillmark-mcp", str(result))
        self.assertEqual(result["structuredContent"]["artifactId"], 42)
        self.assertIn("already displayed to the user", content)
        bridge_mock.assert_awaited_once()

    async def test_mcp_tool_error_remains_visible_to_the_loop(self):
        service = ToolExecutionService()
        raw_result = {
            "isError": True,
            "content": [{"type": "text", "text": "Missing required subject"}],
        }
        ctx = _chat_ctx()

        with (
            patch(
                "conversations.services.tool_execution_service."
                "mcp_tool_executor.execute_tool_call",
                new=AsyncMock(return_value=raw_result),
            ),
            patch(
                "conversations.services.tool_execution_service."
                "maybe_create_pdf_artifact",
                new=AsyncMock(),
            ) as bridge_mock,
        ):
            result, content, is_error = await service._execute_mcp(
                "quillmark", "create_document", {}, ctx
            )

        self.assertTrue(is_error)
        self.assertTrue(result["isError"])
        self.assertEqual(content, "Missing required subject")
        bridge_mock.assert_not_awaited()

    async def test_bridge_failure_is_safe_and_visible_to_the_loop(self):
        service = ToolExecutionService()
        ctx = _chat_ctx()
        raw_result = {
            "structuredContent": {
                "url": "http://internal/artifact.pdf",
                "mimeType": "application/pdf",
            }
        }
        outcome = BridgeResult(
            BridgeStatus.FAILED,
            error="The rendered PDF could not be imported into DARE.",
        )
        with (
            patch(
                "conversations.services.tool_execution_service."
                "mcp_tool_executor.execute_tool_call",
                new=AsyncMock(return_value=raw_result),
            ),
            patch(
                "conversations.services.tool_execution_service."
                "maybe_create_pdf_artifact",
                new=AsyncMock(return_value=outcome),
            ),
        ):
            result, content, is_error = await service._execute_mcp(
                "quillmark", "create_document", {}, ctx
            )

        self.assertTrue(is_error)
        self.assertNotIn("http://internal", str(result))
        self.assertEqual(content, outcome.error)

    async def test_a_refused_call_keeps_the_reason_the_service_gave(self):
        ctx = _chat_ctx()
        ctx.policy = RunFreely()
        ctx.offered_tools = {"monid__run"}
        ctx.store = AsyncMock(turn_key="42")
        ctx.emitter = AsyncMock()
        refusal = {
            "isError": True,
            "content": [{"type": "text", "text": "Rate limited. Retry in 763s."}],
        }
        with patch(
            "conversations.services.tool_execution_service."
            "mcp_tool_executor.execute_tool_call",
            new=AsyncMock(return_value=refusal),
        ):
            await ToolExecutionService().execute_round(
                [ToolCallRequest(id="call-1", name="monid__run", arguments="{}")],
                ctx,
                round_index=1,
            )
        saved = ctx.store.save_tool_call.await_args.kwargs
        self.assertEqual(saved["error"], "Rate limited. Retry in 763s.")
