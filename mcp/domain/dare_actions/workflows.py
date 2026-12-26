from mcp.domain.dare_actions.types import Action, Effect, Input, Kind, one, switch

AREA = "Workflows"
_WORKFLOW = "/api/workflows/{workflow_id}/"
_PAGE = "/workflows/{workflow_id}/edit"
_THE_WORKFLOW = one(Kind.WORKFLOW, "Id from list_my_workflows.")
_SHOWN = ("id", "title")

ACTIONS = (
    Action(
        name="read_workflow",
        area=AREA,
        effect=Effect.READS,
        method="GET",
        path=_WORKFLOW,
        does="A workflow's steps and how they are connected.",
        words="nodes steps explain details",
        inputs={"workflow_id": _THE_WORKFLOW},
        shows=("id", "title", "description", "mode", "nodes", "edges"),
    ),
    Action(
        name="list_workflow_runs",
        area=AREA,
        effect=Effect.READS,
        method="GET",
        path="/api/workflow-runs/",
        does="The latest runs of the user's workflows: when, and how each ended.",
        words="history results executions",
        shows=("id", "workflow", "workflow_title", "status", "started_at", "ended_at"),
    ),
    Action(
        name="read_workflow_run",
        area=AREA,
        effect=Effect.READS,
        method="GET",
        path="/api/workflow-runs/{run_id}/",
        does="What each step of one workflow run produced, or why it failed.",
        words="results output error",
        inputs={
            "run_id": Input(
                {"type": "integer", "description": "Id from list_workflow_runs."},
                required=True,
            )
        },
    ),
    Action(
        name="copy_workflow",
        area=AREA,
        effect=Effect.ADDS,
        method="POST",
        path=_WORKFLOW + "clone/",
        does="Make a copy of one of the user's workflows.",
        title="Copy the workflow “{workflow_id}”",
        button="Copy workflow",
        words="duplicate clone",
        inputs={"workflow_id": _THE_WORKFLOW},
        shows=_SHOWN,
        opens="/workflows/{id}/edit",
    ),
    Action(
        name="set_workflow_manual_mode",
        area=AREA,
        effect=Effect.CHANGES,
        method="PATCH",
        path=_WORKFLOW,
        does="Make a workflow stop after each step for the user to check, or run "
        "through on its own.",
        title="Change how “{workflow_id}” runs",
        words="step by step pause validate",
        inputs={
            "workflow_id": _THE_WORKFLOW,
            "manual_mode_enabled": switch(
                "Stop after each step.", "Step by step", required=True
            ),
        },
        shows=(*_SHOWN, "manual_mode_enabled"),
        puts_back=True,
        opens=_PAGE,
    ),
    Action(
        name="publish_workflow",
        area=AREA,
        effect=Effect.SHARES,
        method="POST",
        path=_WORKFLOW + "publish/",
        does="Publish a workflow for other people to copy, or take it back to private.",
        title="Change who can copy “{workflow_id}”",
        words="public share unpublish private",
        inputs={
            "workflow_id": _THE_WORKFLOW,
            "is_published": switch(
                "True to publish, false to make it private.", "Public", required=True
            ),
        },
        record=_WORKFLOW,
        flips="is_published",
        shows=(*_SHOWN, "is_published"),
        opens=_PAGE,
    ),
)
