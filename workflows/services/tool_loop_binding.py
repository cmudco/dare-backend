"""
Workflows' implementation of the tool-loop seam.

The same ``ToolLoopService`` that runs chat turns runs workflow steps; this
binding maps its host hooks onto workflow surfaces — ``WorkflowStepToolCall``
rows for persistence, ``WorkflowRunStep.context_trace``/``retrieval_trace``
for traces, and the workflow ``EventEmitter``'s ``step_streaming`` contract
for text. Tool lifecycle events go out through the raw send callback with
workflow correlation keys, byte-identical to chat's payloads otherwise.

Billing stays end-of-step (``_process_billing``): a step that started is never
cut off, only counted against what may start next to it.
"""

import logging
from typing import Any, Dict, Optional, Tuple

from channels.db import database_sync_to_async
from django.utils import timezone

from artifacts.models import ArtifactGroup
from conversations.constants import ToolCallOrigin, ToolCallStatus
from core.services.llm_helpers.retrieval_targets import WorkflowRetrievalTarget
from core.services.rag.dtos import CitationLedger
from core.services.tool_loop.binding import ArtifactHost
from core.services.tool_loop.persistence import serialize_persisted_result
from core.services.tool_loop.policy import ToolLoopPolicy
from core.services.turn_credit import TurnCredit
from workflows.handlers.event_emitter import EventEmitter
from workflows.models import WorkflowRunStep, WorkflowStepToolCall

logger = logging.getLogger(__name__)


class WorkflowToolLoopStore:
    """Persists one workflow step's tool calls and context trace."""

    def __init__(
        self, run_step: WorkflowRunStep, citations: Optional[CitationLedger] = None
    ) -> None:
        self._run_step = run_step
        self.turn_key = f"ws{run_step.id}"
        # One target per step run: its once-per-turn trace reset must
        # survive across repeated search_documents calls in the same loop.
        self.retrieval_target = WorkflowRetrievalTarget(run_step, citations)

    @database_sync_to_async
    def clear_prior_tool_calls(self) -> None:
        """Re-run of a step: drop its previous tool-call and artifact rows."""
        self.clear_prior_tool_calls_sync()

    def clear_prior_tool_calls_sync(self) -> None:
        deleted, _ = WorkflowStepToolCall.objects.filter(
            workflow_run_step=self._run_step
        ).delete()
        # A re-run replaces the step's output wholesale — its previous
        # artifacts would otherwise linger as stale duplicates.
        groups_deleted, _ = ArtifactGroup.objects.filter(
            workflow_run_step=self._run_step
        ).delete()
        if deleted or groups_deleted:
            logger.info(
                "[WorkflowToolLoopStore] Cleared %s prior tool calls and %s "
                "artifact groups for re-run step %s",
                deleted,
                groups_deleted,
                self._run_step.id,
            )

    @database_sync_to_async
    def save_context_trace(self, trace: Dict[str, Any]) -> None:
        self._run_step.context_trace = trace
        self._run_step.save(update_fields=["context_trace"])

    @database_sync_to_async
    def save_tool_call(
        self,
        *,
        call: Any,
        server_slug: str,
        origin: str,
        arguments: Optional[Dict[str, Any]],
        raw_result: Dict[str, Any],
        model_text: str,
        status: str,
        error: str,
        round_index: int,
        execution_time_ms: int,
    ) -> None:
        try:
            result_text = None
            if raw_result and status == ToolCallStatus.COMPLETED:
                result_text = serialize_persisted_result(raw_result)
            WorkflowStepToolCall.objects.create(
                workflow_run_step=self._run_step,
                tool_call_id=call.id,
                server_slug=server_slug,
                origin=(
                    origin if origin in ToolCallOrigin.values else ToolCallOrigin.MCP
                ),
                tool_name=call.name,
                arguments=arguments,
                status=status,
                result=result_text,
                error=error or None,
                executed_at=timezone.now(),
                round_index=round_index,
                execution_time_ms=execution_time_ms,
            )
        except Exception as exc:
            logger.error("Failed to save WorkflowStepToolCall: %s", exc)


class WorkflowStreamSink:
    """Adapts the loop's accumulated text to step_streaming's delta contract."""

    def __init__(self, emitter: EventEmitter, node_id: str) -> None:
        self._emitter = emitter
        self._node_id = node_id
        self._sent_chars = 0
        self._chunks_sent = 0

    async def text(self, accumulated_text: str) -> None:
        delta = accumulated_text[self._sent_chars :]
        self._sent_chars = len(accumulated_text)
        if not delta:
            return
        self._chunks_sent += 1
        await self._emitter.step_streaming(self._node_id, delta, self._chunks_sent)

    async def thinking(self, accumulated_text: str, thinking_summary: str) -> None:
        """Workflow steps have no thinking UI; visible text flows via text()."""


class WorkflowBillingGate:
    """A step starts only with credit for it, and then runs to its end."""

    def __init__(self, credit: TurnCredit) -> None:
        self._credit = credit

    async def expect(self, input_tokens: int) -> Tuple[bool, Optional[Dict[str, Any]]]:
        return await self._credit.expect(input_tokens)

    async def check(
        self, usage_totals: Dict[str, Any]
    ) -> Tuple[bool, Optional[Dict[str, Any]]]:
        await self._credit.check(usage_totals)
        return True, None


class WorkflowToolLoopBinding:
    """Bundles the workflow implementations of the tool-loop seam."""

    def __init__(
        self,
        *,
        run_step: WorkflowRunStep,
        node_id: str,
        user: Any,
        emitter: EventEmitter,
        send_callback: Any,
        policy: ToolLoopPolicy,
        credit: TurnCredit,
        citations: Optional[CitationLedger] = None,
    ) -> None:
        # Chat-only context: tools that require a Message/Conversation
        # error cleanly inside the execution service.
        self.message = None
        self.conversation = None
        self.user = user
        self.send_callback = send_callback
        self.correlation = {
            "workflow_run_id": run_step.workflow_run_id,
            "node_id": node_id,
            "run_step_id": run_step.id,
        }
        self.artifact_host = ArtifactHost(
            workflow_run_step=run_step,
            event_context={
                "workflowRunId": run_step.workflow_run_id,
                "nodeId": node_id,
                "runStepId": run_step.id,
            },
        )
        self.store = WorkflowToolLoopStore(run_step, citations)
        self.sink = WorkflowStreamSink(emitter, node_id)
        self.gate = WorkflowBillingGate(credit)
        self.policy = policy
