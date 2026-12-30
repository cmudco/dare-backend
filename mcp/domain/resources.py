"""The parts of DARE that Ask DARE may use, by the address of their endpoints.

This is the whole allow-list: an address that starts with none of these is never
offered. Accounts, payments, keys, admin and research are left out on purpose.
A new part of DARE needs one row here; its endpoints then follow by themselves. So
does something that lives inside another, such as "/api/projects/{project_id}/parts/".
"""

import re
from dataclasses import dataclass
from typing import Mapping, Optional, Tuple

from mcp.domain.ask_dare import TEXT_IDS, Kind


@dataclass(frozen=True)
class Resource:
    # The heading its actions stand under.
    area: str
    # What one of them is called; a Kind when DARE can look up its name by id.
    thing: Kind | str
    # What the id in an address is called.
    id_name: str = ""
    # Where the model gets such an id.
    found_by: str = ""
    # Where the user sees it; {} is its id.
    page: str = ""
    # The fields that identify it.
    shows: Tuple[str, ...] = ("id", "name")
    id_is_text: bool = False
    # What sharing calls it; empty when it cannot be shared.
    shared_as: str = ""
    # Its endpoints can hold more than Ask DARE may touch, so each needs a note.
    only_noted: bool = False

    @property
    def kind(self) -> str:
        return self.thing if isinstance(self.thing, Kind) else ""

    @property
    def id_type(self) -> str:
        return "string" if self.id_is_text or self.thing in TEXT_IDS else "integer"


RESOURCES: Mapping[str, Resource] = {
    "/api/conversations/": Resource(
        "Chats",
        Kind.CHAT,
        "conversation_id",
        "list_my_conversations, or of the open chat",
        "/conversation/{}",
        ("conversation_id", "title"),
        shared_as="conversation",
    ),
    "/api/files/": Resource("Files", Kind.FILE, "file_id", "list_my_files", "/files"),
    "/api/folders/": Resource(
        "Files", Kind.FOLDER, "folder_id", "list_folders", "/files"
    ),
    "/api/tags/": Resource(
        "Files", Kind.TAG, "tag_id", "list_tags", "/files", ("id", "label")
    ),
    "/api/knowledge-graphs/": Resource(
        "Knowledge graphs",
        Kind.GRAPH,
        "graph_id",
        "list_my_graphs",
        "/knowledge-graphs/{}",
        ("id", "name", "status_label"),
    ),
    "/api/projects/": Resource(
        "Projects",
        Kind.PROJECT,
        "project_id",
        "list_my_projects",
        "/projects/{}",
        shared_as="project",
    ),
    "/api/prompts/": Resource(
        "Prompts",
        Kind.PROMPT,
        "prompt_id",
        "search_my_prompts",
        "/templates/prompts",
        ("id", "title"),
        shared_as="prompt",
    ),
    "/api/library/": Resource(
        "Prompts",
        Kind.LIBRARY_PROMPT,
        "library_prompt_id",
        "browse_prompt_library",
        "/templates/prompts",
        ("id", "title"),
    ),
    "/api/agents/": Resource(
        "Agents", Kind.AGENT, "agent_id", "list_agents", "/templates/agents"
    ),
    "/api/workflows/": Resource(
        "Workflows",
        Kind.WORKFLOW,
        "workflow_id",
        "list_my_workflows",
        "/workflows/{}/edit",
        ("id", "title"),
        shared_as="workflow",
    ),
    "/api/workflow-runs/": Resource(
        "Workflows", "workflow run", "run_id", "list_workflow_runs"
    ),
    "/api/sharing/": Resource("Sharing", "share"),
    "/api/memory/": Resource("Memory", "memory"),
    "/api/memory/items/": Resource(
        "Memory",
        Kind.MEMORY,
        "memory_id",
        "search_memories",
        "/settings/memory",
        ("id", "content"),
    ),
    "/api/memory/v2/sessions/": Resource("Chats", "past chat"),
    "/api/ensemble-presets/": Resource(
        "Panel briefs",
        Kind.BRIEF,
        "brief_id",
        "list_panel_briefs",
        "/conversation",
    ),
    "/api/libraries/": Resource(
        "Shared libraries",
        Kind.LIBRARY,
        "library_id",
        "browse_shared_libraries",
        "/files",
    ),
    "/mcp/api/servers/": Resource("Connected services", "service", only_noted=True),
    "/mcp/api/executions/": Resource(
        "Connected services", "service call", only_noted=True
    ),
    "/api/release-notes/": Resource("DARE", "release note"),
}


SHARED_AS: Mapping[Kind, str] = {
    resource.thing: resource.shared_as
    for resource in RESOURCES.values()
    if resource.shared_as
}


def resource_at(path: str) -> Optional[Tuple[str, Resource]]:
    """The most specific part of DARE this address belongs to, if it may be used,
    and where that part begins."""
    fitting = [each for each in RESOURCES if _bare(path).startswith(_bare(each))]
    prefix = max(fitting, key=len, default="")
    return (prefix, RESOURCES[prefix]) if prefix else None


def resource_with_ids_at(path: str) -> Optional[Resource]:
    """The part of DARE whose ids stand right after this address."""
    return next(
        (each for at, each in RESOURCES.items() if _bare(at) == _bare(path)), None
    )


def _bare(path: str) -> str:
    """Whatever the ids in it are called."""
    return re.sub(r"{\w+}", "{}", path)
