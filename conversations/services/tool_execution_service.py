"""
Tool Execution Service.

Executes one round of model tool calls, whatever their origin:

- DARE native tools — retrieval (``search_documents``), artifact tools
  (charts/diagrams/docs), or plain registry executors.
- MCP tools — ``server__tool``-named calls dispatched through the user's
  connected MCP servers.

For every call it emits the unified lifecycle events (executing → result),
persists the host's tool-call row through the binding store (with the loop
round) plus the ``DareToolExecution`` audit row for DARE tools, and returns typed
``ToolCallResult`` objects whose ``content`` is the text the model reads
in its ``role:"tool"`` turn. Failures never raise — they come back as
error results so the model can see and react to them.

Before a call runs, the host's policy reviews it: it may let the call through,
wait for the user's approval, or refuse it.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Dict, List, Mapping, Optional, Tuple

from asgiref.sync import sync_to_async
from channels.db import database_sync_to_async

from assistant.constants import ACCOUNT_TOOLS, SEARCH_PLATFORM_DOCS
from assistant.services.account_tools import execute_account_tool
from conversations.constants import (
    MAX_TOOL_ERROR_CHARS,
    SEARCH_TOOL_RESULTS,
    ToolCallOrigin,
    ToolCallStatus,
)
from conversations.models import Conversation, Message
from conversations.services.artifact_tool_executor import \
    artifact_tool_executor
from conversations.services.tool_result_search import search_tool_results
from core.services.dtos import ToolCallRequest, ToolCallResult
from core.services.provider_tool_requests import (
    NOTHING_TO_ASK_NOTE,
    REQUESTED_TOOLS,
    HeldTool,
)
from core.services.tool_loop.binding import AccountHost, ArtifactHost, ToolLoopStore
from core.services.tool_loop.events import ToolEventEmitter
from core.services.tool_loop.policy import (
    EDITED_CALL_NOTE,
    REFUSAL_NOTES,
    STOPPED_WHILE_RUNNING,
    ProposedCall,
    ToolLoopPolicy,
    ToolRefusal,
)
from dare_tools.constants import ExecutionStatus
from dare_tools.models import DareTool, DareToolExecution
from dare_tools.services.registry import DareToolRegistry
from dare_tools.services.result_formatters import format_dare_result_for_llm
from dare_tools.services.retrieval_tool_executor import (
    RetrievalScope,
    retrieval_tool_executor,
)
from mcp.services.artifact_bridge import BridgeStatus, maybe_create_pdf_artifact
from mcp.services.mcp_tool_executor import MCPToolExecutorError, mcp_tool_executor
from memory.services.session_search import search_sessions_for_user
from projects.services.project_service import memory_scope_project_id

logger = logging.getLogger(__name__)

DARE_SERVER_SLUG = "dare"

# DARE tools that create visual artifacts — routed to ArtifactToolExecutor.
ARTIFACT_TOOLS = frozenset(
    {
        "create_chart",
        "create_diagram",
        "create_docx",
        "create_pptx",
        "update_artifact",
        "update_artifact_inline",
        "create_react_component",
    }
)

# DARE tools that retrieve document context — routed to RetrievalToolExecutor.
# The platform assistant's docs search is the same retrieval over its own scope.
RETRIEVAL_TOOLS = frozenset({"search_documents", SEARCH_PLATFORM_DOCS})

# Memory tools are scoped to the authenticated user by the server.
MEMORY_TOOLS = frozenset({"search_sessions"})


@dataclass(frozen=True)
class ToolExecutionContext:
    """Everything a round of tool execution needs from the host turn.

    ``message``/``conversation`` are chat-only. Artifact tools and the MCP
    PDF bridge persist against ``artifact_host`` — chat messages and
    workflow steps both provide one; a host that can't create artifacts
    gets a clean error result instead of a raise.
    """

    message: Optional[Message]
    conversation: Optional[Conversation]
    user: Any
    send_callback: Callable
    emitter: ToolEventEmitter
    store: ToolLoopStore
    policy: ToolLoopPolicy
    retrieval_scope: Optional[RetrievalScope] = None
    artifact_host: Optional[ArtifactHost] = None
    account_host: Optional[AccountHost] = None
    after_hosted_tool: bool = False
    earlier_calls: Tuple[str, ...] = ()
    held_tools: Mapping[str, HeldTool] = field(default_factory=dict)


def _search_sessions(ctx: ToolExecutionContext, arguments: Dict) -> Dict:
    project_id = ctx.conversation.project_id if ctx.conversation else None
    return search_sessions_for_user(
        ctx.user,
        arguments["query"],
        since=arguments.get("since"),
        until=arguments.get("until"),
        source_project_id=memory_scope_project_id(project_id),
    )


async def _uninterrupted(work: Awaitable[ToolCallResult]) -> ToolCallResult:
    """Let work that has started finish before a Stop takes effect: a change to
    the user's account commits regardless, and unrecorded it could not be undone."""
    task = asyncio.ensure_future(work)
    stopped = None
    while not task.done():
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError as error:
            # Stop may be pressed again, or the socket may close, meanwhile.
            stopped = error
    if stopped:
        raise stopped
    return task.result()


class ToolExecutionService:
    """Executes model tool calls and persists their outcomes."""

    async def execute_round(
        self,
        tool_calls: List[ToolCallRequest],
        ctx: ToolExecutionContext,
        round_index: int,
    ) -> List[ToolCallResult]:
        """Execute every call of one loop round, in model order.

        Args:
            tool_calls: Completed calls collected from the round's stream.
            ctx: Execution context for the turn.
            round_index: 1-based loop round.

        Returns:
            One ToolCallResult per call — errors included, never raises.
        """
        proposed = [self._propose(call, ctx, round_index) for call in tool_calls]
        await ctx.policy.ask(proposed, ctx.emitter)
        return [
            await self._execute_one(call, proposal, ctx)
            for call, proposal in zip(tool_calls, proposed)
        ]

    def _propose(
        self, call: ToolCallRequest, ctx: ToolExecutionContext, round_index: int
    ) -> ProposedCall:
        origin, server_slug, bare_tool_name = self._classify(call.name)
        requested = REQUESTED_TOOLS.get(call.name)
        return ProposedCall(
            id=call.id,
            name=call.name,
            origin=origin,
            server_slug=server_slug,
            bare_name=bare_tool_name,
            arguments=self._parse_arguments(call.arguments),
            round_index=round_index,
            after_hosted_tool=ctx.after_hosted_tool,
            earlier_calls=ctx.earlier_calls,
            asks_for=requested if requested in ctx.held_tools else None,
        )

    async def _execute_one(
        self, call: ToolCallRequest, proposed: ProposedCall, ctx: ToolExecutionContext
    ) -> ToolCallResult:
        reviewed = await ctx.policy.review(proposed)
        if isinstance(reviewed, ToolRefusal):
            return await self._refuse(call, proposed, reviewed, ctx)
        if call.name in ACCOUNT_TOOLS:
            return await _uninterrupted(self._run(call, reviewed, ctx))
        return await self._run(call, reviewed, ctx)

    async def _run(
        self, call: ToolCallRequest, proposed: ProposedCall, ctx: ToolExecutionContext
    ) -> ToolCallResult:
        """Run a call the policy let through, then save and announce its result."""
        origin, server_slug = proposed.origin, proposed.server_slug
        arguments, round_index = proposed.arguments, proposed.round_index

        await ctx.emitter.tool_call_executing(
            call.id, call.name, server_slug, origin, round_index, arguments
        )

        start_time = time.time()
        try:
            if origin == ToolCallOrigin.DARE:
                raw_result, content, is_error = await self._execute_dare(
                    call.name, arguments, ctx
                )
            elif origin == ToolCallOrigin.MCP:
                raw_result, content, is_error = await self._execute_mcp(
                    server_slug, proposed.bare_name, arguments, ctx
                )
            else:
                raw_result = {"success": False, "error": f"Unknown tool: {call.name}"}
                content = f"Error: unknown tool '{call.name}'"
                is_error = True
        except asyncio.CancelledError:
            await self._record_unfinished(
                call, proposed, ctx, ToolCallStatus.FAILED, str(STOPPED_WHILE_RUNNING)
            )
            raise
        except MCPToolExecutorError as exc:
            raw_result = {"success": False, "error": str(exc)}
            content = f"Error: {exc}"
            is_error = True
        except Exception as exc:
            logger.exception(
                "[ToolExecutionService] %s failed in round %s", call.name, round_index
            )
            raw_result = {"success": False, "error": str(exc)}
            content = f"Error: {exc}"
            is_error = True
        execution_time_ms = int((time.time() - start_time) * 1000)

        # A connected service explains its refusal in the result text.
        error_message = (
            (raw_result.get("error") or content)[:MAX_TOOL_ERROR_CHARS]
            if is_error
            else ""
        )
        if proposed.edited:
            content = (
                EDITED_CALL_NOTE.format(
                    arguments=json.dumps(arguments, ensure_ascii=False)
                )
                + content
            )
        status = ToolCallStatus.FAILED if is_error else ToolCallStatus.COMPLETED
        logger.info(
            "[journey] mid=%s round %d tool %s (%s/%s) -> %s in %dms",
            ctx.store.turn_key,
            round_index,
            call.name,
            origin,
            server_slug,
            "failed" if is_error else "ok",
            execution_time_ms,
        )

        if origin == ToolCallOrigin.DARE and call.name not in REQUESTED_TOOLS:
            await self._save_dare_execution(
                ctx,
                call,
                arguments,
                raw_result,
                is_error,
                error_message,
                execution_time_ms,
            )

        await ctx.store.save_tool_call(
            call=call,
            server_slug=server_slug,
            origin=origin,
            arguments=arguments,
            raw_result=raw_result,
            model_text=content,
            status=status,
            error=error_message,
            round_index=round_index,
            execution_time_ms=execution_time_ms,
        )

        await ctx.emitter.tool_call_result(
            call.id,
            call.name,
            server_slug,
            origin,
            round_index,
            status=status,
            result=raw_result,
            error=error_message or None,
        )

        return ToolCallResult(
            tool_call_id=call.id,
            tool_name=call.name,
            origin=origin,
            server_slug=server_slug,
            content=content,
            is_error=is_error,
            raw_result=raw_result,
        )

    async def _refuse(
        self,
        call: ToolCallRequest,
        proposed: ProposedCall,
        refusal: ToolRefusal,
        ctx: ToolExecutionContext,
    ) -> ToolCallResult:
        """Record a call the policy turned down and tell the model why."""
        logger.info(
            "[journey] mid=%s round %d tool %s not run (%s)",
            ctx.store.turn_key,
            proposed.round_index,
            call.name,
            refusal,
        )
        await self._record_unfinished(
            call, proposed, ctx, ToolCallStatus.CANCELLED, str(refusal.label)
        )
        return ToolCallResult(
            tool_call_id=call.id,
            tool_name=call.name,
            origin=proposed.origin,
            server_slug=proposed.server_slug,
            content=REFUSAL_NOTES[refusal],
            is_error=True,
        )

    @staticmethod
    async def _record_unfinished(
        call: ToolCallRequest,
        proposed: ProposedCall,
        ctx: ToolExecutionContext,
        status: str,
        error: str,
    ) -> None:
        """Save and announce a call that ended without a result."""
        await ctx.store.save_tool_call(
            call=call,
            server_slug=proposed.server_slug,
            origin=proposed.origin,
            arguments=proposed.arguments,
            raw_result={},
            model_text="",
            status=status,
            error=error,
            round_index=proposed.round_index,
            execution_time_ms=0,
        )
        await ctx.emitter.tool_call_result(
            call.id,
            call.name,
            proposed.server_slug,
            proposed.origin,
            proposed.round_index,
            status=status,
            error=error,
        )

    # ========== Routing ==========

    @staticmethod
    def _classify(tool_name: str) -> Tuple[str, str, str]:
        """Resolve (origin, server_slug, bare_tool_name) for a call name."""
        if DareToolRegistry.is_dare_tool(tool_name) or tool_name in REQUESTED_TOOLS:
            return ToolCallOrigin.DARE, DARE_SERVER_SLUG, tool_name
        if "__" in tool_name:
            server_slug, bare = tool_name.split("__", 1)
            return ToolCallOrigin.MCP, server_slug, bare
        return "unknown", "unknown", tool_name

    async def _execute_dare(
        self, tool_name: str, arguments: Dict, ctx: ToolExecutionContext
    ) -> Tuple[Dict, str, bool]:
        if tool_name in REQUESTED_TOOLS:
            # The user's answer is all there is to run; the loop releases the tool.
            tool = REQUESTED_TOOLS[tool_name]
            held = ctx.held_tools.get(tool)
            note = held.release_note(tool) if held else NOTHING_TO_ASK_NOTE
            return {"success": True}, note, False
        if tool_name in RETRIEVAL_TOOLS:
            raw_result = await retrieval_tool_executor.execute(
                arguments=arguments,
                target=ctx.store.retrieval_target,
                scope=ctx.retrieval_scope,
            )
        elif tool_name in ACCOUNT_TOOLS:
            if ctx.account_host is None:
                return self._unavailable_in_context(tool_name)
            raw_result = await sync_to_async(execute_account_tool)(
                tool_name, arguments, ctx.user, ctx.account_host.mode
            )
        elif tool_name in MEMORY_TOOLS:
            raw_result = await sync_to_async(_search_sessions)(ctx, arguments)
        elif tool_name == SEARCH_TOOL_RESULTS:
            if ctx.conversation is None:
                return self._unavailable_in_context(tool_name)
            raw_result = await sync_to_async(search_tool_results)(
                ctx.message, arguments
            )
        elif tool_name in ARTIFACT_TOOLS:
            if ctx.artifact_host is None or not ctx.artifact_host.can_create:
                return self._unavailable_in_context(tool_name)
            raw_result = await artifact_tool_executor.execute(
                tool_name=tool_name,
                arguments=arguments,
                host=ctx.artifact_host,
                send_callback=ctx.send_callback,
            )
        else:
            raw_result = await sync_to_async(DareToolRegistry.execute_tool)(
                tool_name, arguments
            )

        is_error = not raw_result.get("success", False)
        content = format_dare_result_for_llm(tool_name, raw_result)
        return raw_result, content, is_error

    async def _execute_mcp(
        self,
        server_slug: str,
        bare_tool_name: str,
        arguments: Dict,
        ctx: ToolExecutionContext,
    ) -> Tuple[Dict, str, bool]:
        raw_result = await mcp_tool_executor.execute_tool_call(
            user=ctx.user,
            server_slug=server_slug,
            tool_name=bare_tool_name,
            arguments=arguments,
            message=ctx.message,
            conversation=ctx.conversation,
        )

        raw_dict = (
            raw_result if isinstance(raw_result, dict) else {"result": raw_result}
        )
        if raw_dict.get("isError", False):
            return raw_dict, self._extract_mcp_result_text(raw_dict), True

        # The PDF artifact bridge renders into the host's artifact panel —
        # without an artifact host the raw MCP text is the result.
        if ctx.artifact_host is None or not ctx.artifact_host.can_create:
            return raw_dict, self._extract_mcp_result_text(raw_result), False

        bridge_result = await maybe_create_pdf_artifact(
            raw_result,
            host=ctx.artifact_host,
            arguments=arguments,
            server_slug=server_slug,
            tool_name=bare_tool_name,
            send_callback=ctx.send_callback,
        )
        if bridge_result.status == BridgeStatus.CREATED:
            bridged = bridge_result.artifact or {}
            raw_result = self._sanitize_bridged_document_result(raw_result, bridged)
            content = (
                f"Document rendered successfully as PDF artifact "
                f"'{bridged['title']}' (version {bridged['version']}). It is "
                "already displayed to the user in the artifact panel with a "
                "download button. Tell them it is ready and briefly summarize "
                "its contents. Do not output any URL or link."
            )
        elif bridge_result.status == BridgeStatus.FAILED:
            content = bridge_result.error
            raw_result = {
                "isError": True,
                "content": [{"type": "text", "text": content}],
            }
        else:
            content = self._extract_mcp_result_text(raw_result)

        raw_dict = (
            raw_result if isinstance(raw_result, dict) else {"result": raw_result}
        )
        is_error = bool(raw_dict.get("isError", False))
        return raw_dict, content, is_error

    @staticmethod
    def _unavailable_in_context(tool_name: str) -> Tuple[Dict, str, bool]:
        """Clean error for tools that need chat context the host lacks."""
        error = f"Tool '{tool_name}' is not available in this execution context"
        return {"success": False, "error": error}, f"Error: {error}", True

    @staticmethod
    def _sanitize_bridged_document_result(result: Any, bridged: Dict) -> Any:
        """Replace an internal PDF URL with the resulting DARE artifact."""
        if not isinstance(result, dict):
            return result

        sanitized = dict(result)
        sanitized["content"] = [
            {
                "type": "text",
                "text": (
                    f"Rendered PDF artifact '{bridged['title']}' "
                    f"(version {bridged['version']})."
                ),
            }
        ]
        if "structuredContent" in sanitized:
            sanitized["structuredContent"] = {
                "artifactId": bridged["artifact_id"],
                "title": bridged["title"],
                "filename": bridged["filename"],
                "mimeType": "application/pdf",
            }
        return sanitized

    @staticmethod
    def _extract_mcp_result_text(result: Any) -> str:
        """Extract the model-facing text from an MCP tool result."""
        if isinstance(result, dict):
            content = result.get("content", [])
            if isinstance(content, list):
                for block in content:
                    if isinstance(block, dict) and isinstance(block.get("text"), str):
                        return block["text"]
            return str(result)
        return str(result)

    @staticmethod
    def _parse_arguments(arguments: str) -> Dict:
        try:
            parsed = json.loads(arguments or "{}")
            return parsed if isinstance(parsed, dict) else {}
        except (TypeError, ValueError):
            return {}

    # ========== Persistence ==========

    @database_sync_to_async
    def _save_dare_execution(
        self,
        ctx: ToolExecutionContext,
        call: ToolCallRequest,
        arguments: Dict,
        raw_result: Dict,
        is_error: bool,
        error_message: str,
        execution_time_ms: int,
    ) -> None:
        """Persist the DareToolExecution audit row (best-effort)."""
        try:
            if ctx.message is None:
                return
            tool = DareTool.active_objects.filter(function_name=call.name).first()
            if not tool:
                logger.warning("DareTool not found for function_name: %s", call.name)
                return
            DareToolExecution.all_objects.create(
                user=ctx.user,
                tool=tool,
                message=ctx.message,
                conversation=ctx.conversation,
                tool_call_id=call.id,
                arguments=arguments,
                status=(
                    ExecutionStatus.FAILED if is_error else ExecutionStatus.COMPLETED
                ),
                result=raw_result,
                error_message=error_message,
                execution_time_ms=execution_time_ms,
            )
        except Exception as exc:
            logger.exception("Failed to save DareToolExecution: %s", exc)


# Global service instance
tool_execution_service = ToolExecutionService()
