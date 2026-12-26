"""Memory, panel briefs, shared libraries, connected services and news of DARE."""

from feature_flags.constants import ENABLE_MCP, ENABLE_RAG
from mcp.domain.dare_actions.types import Action, Effect, Input, Kind, one, text

_BRIEF = "/api/ensemble-presets/{brief_id}/"
_BRIEF_INPUTS = {
    "responder": text(
        "What every model answering is told.", "Responders", max_length=4000
    ),
    "evaluator": text("What the evaluator is told.", "Evaluator", max_length=4000),
    "chairman": text("What the chairman is told.", "Chairman", max_length=4000),
    "angles": Input(
        {
            "type": "array",
            "items": {"type": "string", "maxLength": 300},
            "maxItems": 8,
            "description": "One angle for each responder, in order.",
        },
        "Angles",
    ),
}

ACTIONS = (
    Action(
        name="search_memories",
        area="Memory",
        effect=Effect.READS,
        method="POST",
        path="/api/memory/items/search/",
        does="What DARE remembers about the user on a topic.",
        words="facts know about me remembered",
        inputs={"query": text("The topic.", max_length=500, required=True)},
    ),
    Action(
        name="read_memory_summary",
        area="Memory",
        effect=Effect.READS,
        method="GET",
        path="/api/memory/v2/document/",
        does="The summary DARE keeps of who the user is and how they work.",
        words="profile about me know",
        shows=("markdown", "updated_at"),
    ),
    Action(
        name="correct_memory",
        area="Memory",
        effect=Effect.CHANGES,
        method="PATCH",
        path="/api/memory/items/{memory_id}/",
        does="Correct one thing DARE remembers.",
        title="Correct a memory",
        button="Correct",
        words="fix update wrong fact",
        inputs={
            "memory_id": one(Kind.MEMORY, "Id from search_memories.", "Says now"),
            "content": text(
                "The right version.", "Will say", max_length=2000, required=True
            ),
        },
        shows=("id", "content"),
        opens="/settings/memory",
    ),
    Action(
        name="list_panel_briefs",
        area="Panel briefs",
        effect=Effect.READS,
        method="GET",
        path="/api/ensemble-presets/",
        does="The user's saved briefs: what each model is told when several answer as "
        "a panel or council.",
        words="ensemble council roles presets",
        shows=("id", "name", "responder", "evaluator", "chairman", "angles"),
    ),
    Action(
        name="create_panel_brief",
        area="Panel briefs",
        effect=Effect.ADDS,
        method="POST",
        path="/api/ensemble-presets/",
        does="Save a brief for a panel or council: what each role is told, and an "
        "angle for each responder.",
        title="Save the panel brief “{name}”",
        button="Save brief",
        words="ensemble council roles preset new",
        inputs={
            "name": text("Short name.", max_length=120, required=True),
            **_BRIEF_INPUTS,
        },
        shows=("id", "name"),
        opens="/conversation",
    ),
    Action(
        name="change_panel_brief",
        area="Panel briefs",
        effect=Effect.CHANGES,
        method="PATCH",
        path=_BRIEF,
        does="Change one of the user's saved panel briefs.",
        title="Change the panel brief “{brief_id}”",
        words="ensemble council roles preset edit",
        inputs={
            "brief_id": one(Kind.BRIEF, "Id from list_panel_briefs."),
            "name": text("New name.", "New name", max_length=120),
            **_BRIEF_INPUTS,
        },
        shows=("id", "name"),
        puts_back=True,
        opens="/conversation",
    ),
    Action(
        name="browse_shared_libraries",
        area="Shared libraries",
        effect=Effect.READS,
        method="GET",
        path="/api/libraries/",
        does="Ready-made document collections the user can search in chats, and which "
        "ones they added.",
        words="collections sources public",
        shows=("id", "name", "description", "curator", "is_available", "is_added"),
        flag=ENABLE_RAG,
    ),
    Action(
        name="add_shared_library",
        area="Shared libraries",
        effect=Effect.ADDS,
        method="POST",
        path="/api/libraries/{library_id}/add/",
        does="Add a shared document collection to the user's sources.",
        title="Add the library “{library_id}”",
        button="Add library",
        words="collection sources subscribe",
        inputs={"library_id": one(Kind.LIBRARY, "Id from browse_shared_libraries.")},
        opens="/files",
        flag=ENABLE_RAG,
    ),
    Action(
        name="browse_services",
        area="Connected services",
        effect=Effect.READS,
        method="GET",
        path="/mcp/api/servers/",
        does="Outside services DARE can connect to. The user connects one themselves "
        "in Settings, because it needs their sign-in.",
        words="integrations mcp connect available",
        shows=("name", "slug", "description"),
        flag=ENABLE_MCP,
    ),
    Action(
        name="list_service_calls",
        area="Connected services",
        effect=Effect.READS,
        method="GET",
        path="/mcp/api/executions/",
        does="The latest calls chats made to connected services, and why one failed.",
        words="integrations mcp history errors activity",
        shows=("server_name", "tool_name", "status", "error_message", "created_at"),
        flag=ENABLE_MCP,
    ),
    Action(
        name="read_release_notes",
        area="DARE",
        effect=Effect.READS,
        method="GET",
        path="/api/release-notes/",
        does="What is new in DARE, newest first.",
        words="whats new changes updates version features",
        shows=("version", "title", "summary", "published_at", "items"),
    ),
)
