"""What Ask DARE is told about workflows beyond their API."""

from mcp.domain.ask_dare import NOT_OFFERED, Effect, Note, switch, told

_SHOWN = ("id", "title")

WORKFLOWS = {
    "retrieve": Note(
        name="read_workflow",
        does="A workflow's steps and how they are connected.",
        words="nodes steps explain details",
        shows=("id", "title", "description", "mode", "nodes", "edges"),
    ),
    "clone_workflow": Note(
        name="copy_workflow",
        does="Make a copy of one of the user's workflows.",
        words="duplicate clone",
        effect=Effect.ADDS,
        title="Copy the workflow “{workflow_id}”",
        button="Copy workflow",
        inputs={},
    ),
    "partial_update": Note(
        name="set_workflow_manual_mode",
        does="Make a workflow stop after each step for the user to check, or run "
        "through on its own.",
        words="step by step pause validate",
        title="Change how “{workflow_id}” runs",
        inputs={
            "manual_mode_enabled": told(
                "Stop after each step.", "Step by step", required=True
            )
        },
        shows=(*_SHOWN, "manual_mode_enabled"),
    ),
    "publish_workflow": Note(
        name="publish_workflow",
        does="Publish a workflow for other people to copy, or take it back to private.",
        words="public share unpublish private",
        effect=Effect.SHARES,
        title="Change who can copy “{workflow_id}”",
        inputs={
            "is_published": switch(
                "True to publish, false to make it private.", "Public", required=True
            )
        },
        flips="is_published",
        shows=(*_SHOWN, "is_published"),
    ),
    # list_my_workflows answers it, and a workflow is built on its own page.
    "list": NOT_OFFERED,
    "create": NOT_OFFERED,
    "export_workflow": NOT_OFFERED,
    # The page itself needs these. The user copies what others published there.
    "fork_workflow": NOT_OFFERED,
    "toggle_manual_mode": NOT_OFFERED,
    "update_display_order": NOT_OFFERED,
}

RUNS = {
    "list": Note(
        does="The latest runs of the user's workflows: when, and how each ended.",
        words="history results executions",
        shows=("id", "workflow", "workflow_title", "status", "started_at", "ended_at"),
    ),
    "retrieve": Note(
        does="What each step of one workflow run produced, or why it failed.",
        words="results output error",
    ),
    "get_active_partial_run": NOT_OFFERED,
    "export_pdf": NOT_OFFERED,
}
