"""Read-only tools over DARE's features: graphs, workflows, research,
connections and usage. Every query is scoped to the requesting user."""

from typing import Any, Dict, Optional

from django.db.models import Count, Q

from assistant.constants import (
    FEATURE_ERROR_LENGTH,
    LIST_FEATURE_LIMIT,
    USAGE_TOP_MODELS,
)
from billing.usage_stats import energy_usage, model_usage, period_start
from knowledge_graph.models import KnowledgeGraph
from knowledge_graph.services.graph_view_service import GraphViewService
from mcp.constants import ExecutionStatus
from mcp.models import MCPServer, MCPToolExecution, UserMCPConnection
from research.constants import ResearchProjectStatus, StagingItemStatus
from research.models import ResearchAgentRun, ResearchProject
from users.constants import AuthSourceChoice
from workflows.constants import RUN_STEP_NODE_TYPES, WorkflowKind, WorkflowRunStepStatus
from workflows.models import Workflow, WorkflowRun


def _error(text: Optional[str]) -> Optional[str]:
    return text[:FEATURE_ERROR_LENGTH] if text else None


def list_my_graphs(user) -> Dict[str, Any]:
    graphs = KnowledgeGraph.objects.filter(user=user)
    return {
        "success": True,
        "total": graphs.count(),
        "graphs": [_graph(graph) for graph in graphs[:LIST_FEATURE_LIMIT]],
    }


def _graph(graph: KnowledgeGraph) -> Dict[str, Any]:
    summary = GraphViewService.summary(graph)
    return {
        "id": graph.id,
        "name": graph.name,
        "description": graph.description,
        "status": summary["status_label"],
        "error": _error(graph.error),
        "passages_read": f"{graph.chunks_done} of {graph.chunks_total}",
        "documents": len(summary["file_ids"]),
        "documents_added_since_last_read": len(summary["unread_file_ids"]),
        "relationships": summary["relation_count"],
        "relationship_types": summary["label_count"],
        "relationships_read_on": (
            graph.built_at.date().isoformat() if graph.built_at else None
        ),
        "created_on": graph.created_at.date().isoformat(),
    }


def list_my_workflows(user) -> Dict[str, Any]:
    workflows = Workflow.active_objects.filter(user=user, kind=WorkflowKind.USER)
    rows = list(
        workflows.prefetch_related("root_start_node__data_object")
        .annotate(
            step_count=Count(
                "nodes", filter=Q(nodes__node_type__in=RUN_STEP_NODE_TYPES)
            )
        )
        .order_by("-updated_at")[:LIST_FEATURE_LIMIT]
    )
    latest_runs = {
        run.workflow_id: run
        for run in WorkflowRun.active_objects.filter(user=user, workflow__in=rows)
        .order_by("workflow_id", "-created_at")
        .distinct("workflow_id")
        .prefetch_related("steps")
    }
    return {
        "success": True,
        "total": workflows.count(),
        "workflows": [
            {
                "id": workflow.id,
                "title": workflow.title,
                "description": workflow.description,
                "steps": workflow.step_count,
                "last_run": _workflow_run(latest_runs.get(workflow.id)),
            }
            for workflow in rows
        ],
    }


def _workflow_run(run: Optional[WorkflowRun]) -> Optional[Dict[str, Any]]:
    if run is None:
        return None
    steps = list(run.steps.all())
    failed = next(
        (step for step in steps if step.status == WorkflowRunStepStatus.FAILED), None
    )
    return {
        "status": run.get_status_display(),
        "started_at": run.created_at.isoformat(),
        "steps_completed": sum(
            step.status == WorkflowRunStepStatus.COMPLETED for step in steps
        ),
        "steps_total": len(steps),
        "error": _error(failed.error) if failed else None,
    }


def list_my_research(user) -> Dict[str, Any]:
    projects = ResearchProject.active_objects.filter(user=user)
    rows = list(
        projects.annotate(
            waiting_for_review=Count(
                "staging_items",
                filter=Q(
                    staging_items__status=StagingItemStatus.STAGED,
                    staging_items__is_active=True,
                    staging_items__is_deleted=False,
                ),
            )
        ).order_by("-updated_at")[:LIST_FEATURE_LIMIT]
    )
    latest_runs = {
        run.project_id: run
        for run in ResearchAgentRun.active_objects.filter(user=user, project__in=rows)
        .order_by("project_id", "-created_at")
        .distinct("project_id")
    }
    return {
        "success": True,
        "total": projects.count(),
        "projects": [
            {
                "id": project.id,
                "title": project.title,
                "question": project.question,
                "archived": project.status == ResearchProjectStatus.ARCHIVED,
                "findings_waiting_for_review": project.waiting_for_review,
                "last_run": _research_run(latest_runs.get(project.id)),
            }
            for project in rows
        ],
    }


def _research_run(run: Optional[ResearchAgentRun]) -> Optional[Dict[str, Any]]:
    if run is None:
        return None
    return {
        "role": run.role,
        "status": run.status,
        "progress": run.status_detail or None,
        "error": _error(run.error),
        "started_at": run.created_at.isoformat(),
    }


def list_my_connections(user) -> Dict[str, Any]:
    connections = list(
        UserMCPConnection.active_objects.filter(
            user=user, server__is_active=True, server__is_deleted=False
        ).select_related("server")
    )
    connected = [connection.server_id for connection in connections]
    latest_calls = {
        call.server_id: call
        for call in MCPToolExecution.active_objects.filter(
            user=user, server_id__in=connected
        )
        .order_by("server_id", "-created_at")
        .distinct("server_id")
    }
    return {
        "success": True,
        "connected": [
            {
                "name": connection.server.name,
                "description": connection.server.description,
                "last_call": _service_call(latest_calls.get(connection.server_id)),
            }
            for connection in connections
        ],
        "available_to_connect": list(
            MCPServer.active_objects.exclude(pk__in=connected)
            .order_by("name")
            .values_list("name", flat=True)
        ),
    }


def _service_call(call: Optional[MCPToolExecution]) -> Optional[Dict[str, Any]]:
    if call is None:
        return None
    return {
        "tool": call.tool_name,
        "status": call.status,
        "error": (
            _error(call.error_message) if call.status == ExecutionStatus.ERROR else None
        ),
        "at": call.created_at.isoformat(),
    }


def get_usage_breakdown(user, arguments: Dict[str, Any]) -> Dict[str, Any]:
    period = arguments.get("period") or "all"
    since = period_start(period)
    if since is None and period != "all":
        return {"success": False, "error": f"Unknown period '{period}'."}
    usage = model_usage(user, AuthSourceChoice.DARE, since)
    energy = energy_usage(user, AuthSourceChoice.DARE, since)
    totals = usage["overall_stats"]
    return {
        "success": True,
        "period": period,
        "total_cost": totals["total_cost"],
        "estimated_cost_on_litellm_keys": totals["estimated_cost"],
        "input_tokens": totals["total_input_tokens"],
        "input_tokens_served_from_cache": totals["total_cached_input_tokens"],
        "output_tokens": totals["total_output_tokens"],
        "models_by_cost": [
            {
                "model": row["llm_name"],
                "cost": row["total_cost"],
                "cost_is_estimate": row["is_estimated"],
                "tokens": row["total_tokens"],
                "calls": row["transaction_count"],
            }
            for row in usage["models_billing_stats"][:USAGE_TOP_MODELS]
        ],
        "environmental_impact": {
            **energy["overall_stats"],
            "models_by_energy": [
                {"model": row["llm_name"], "energy_wh": row["energy_wh"]}
                for row in energy["models_breakdown"][:USAGE_TOP_MODELS]
            ],
        },
    }
