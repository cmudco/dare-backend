"""Where the user is in the app, derived from the route they are on.

The client sends only its pathname; this module is the single owner of how
routes map to pages and which record ids a route names. Ids are hints for
the model's tool calls — every tool re-scopes them to the requesting user.
"""

import re
from dataclasses import dataclass
from typing import Optional, Tuple

from assistant.constants import TOUR_PAGES


@dataclass(frozen=True)
class Page:
    key: str
    title: str
    summary: str


PAGES = {
    page.key: page
    for page in (
        Page(
            "conversation",
            "Chat",
            "Chat with AI models; attach files, folders, knowledge graphs, prompts, "
            "tools and connected services, pick the model (or a panel or council of "
            "models), and choose how much the AI does on its own: Manual, "
            "Augmented or Automated.",
        ),
        Page(
            "dashboard",
            "Dashboard",
            "Usage overview: counts of conversations, files, prompts and tokens, "
            "a per-model token breakdown, and an environmental-impact tab.",
        ),
        Page(
            "projects",
            "Projects",
            "Personal projects group conversations with shared files, folders, "
            "libraries, instructions and a default model.",
        ),
        Page(
            "files",
            "Sources",
            "The user's document library: upload, tag, organise into folders, "
            "and watch ingestion (parsing and indexing) status.",
        ),
        Page(
            "knowledge_graphs",
            "Knowledge graphs",
            "Graphs of the people, places and ideas in chosen documents and how "
            "they connect. Relationships are read only after the user approves "
            "the cost; a chat uses a graph once it is picked as a source.",
        ),
        Page(
            "prompts",
            "Templates: Prompts",
            "Saved, reusable system prompts, on the Templates page.",
        ),
        Page(
            "agents",
            "Templates: Agents",
            "Agents are saved chat setups: a prompt, a model (a DARE or "
            "LiteLLM gateway model), settings, sources and tools, applied to a "
            "chat from its Prompts menu. You can set one up for the user.",
        ),
        Page(
            "workflows",
            "Workflows",
            "Multi-step AI pipelines that chain model steps together.",
        ),
        Page(
            "workflow_builder",
            "Workflow builder",
            "The canvas for creating or editing a workflow's steps.",
        ),
        Page(
            "research",
            "Research",
            "Research projects run agents that scout, review and synthesise sources.",
        ),
        Page(
            "settings",
            "Settings",
            "Tabs for Account (details, avatar, password), Appearance, Chat "
            "(default interaction mode, message size, API keys), Background "
            "models, Memory, Integrations and Data (export or delete the account).",
        ),
        Page(
            "help",
            "Help",
            "The user manual, the model catalogue by tier and capability, and "
            "learning modules.",
        ),
        Page(
            "mcp",
            "Settings: Integrations",
            "Connect external MCP tool servers to chat.",
        ),
        Page(
            "memory",
            "Settings: Memory",
            "What DARE remembers about the user across chats.",
        ),
        Page(
            "billing",
            "Billing",
            "Wallet balance, credits, transaction history and cost tracking.",
        ),
        Page(
            "group_wallet",
            "My Groups",
            "The groups a user owns: each group's wallet, members and assessment.",
        ),
        Page("onboarding", "Onboarding", "First-run setup for a new account."),
        Page("other", "Another page", "A page without a dedicated description."),
    )
}

_ROUTES: Tuple[Tuple[re.Pattern, str], ...] = tuple(
    (re.compile(pattern), key)
    for pattern, key in (
        (r"^/conversation(?:/(?P<conversation_id>[\w-]+))?/?$", "conversation"),
        (r"^/projects(?:/(?P<project_id>\d+))?/?$", "projects"),
        (r"^/knowledge-graphs(?:/(?P<graph_id>\d+))?/?$", "knowledge_graphs"),
        (
            r"^/workflows/(?:create|(?P<workflow_id>\d+)/edit)/?$",
            "workflow_builder",
        ),
        (r"^/workflows/?$", "workflows"),
        (r"^/research(?:/.*)?$", "research"),
        (r"^/settings/integrations(?:/.*)?$", "mcp"),
        (r"^/settings/memory/?$", "memory"),
        (r"^/settings(?:/(?:appearance|chat|background-models|data))?/?$", "settings"),
        (r"^/templates(?:/prompts)?/?$", "prompts"),
        (r"^/templates/agents/?$", "agents"),
        (r"^/billing/?$", "billing"),
        (r"^/(groups|group-wallet)/?$", "group_wallet"),
        (r"^/help(?:/user-guide(?:/.*)?)?/?$", "help"),
        (r"^/(?P<page>dashboard|files|onboarding)/?$", ""),
    )
)


@dataclass(frozen=True)
class PageContext:
    path: str
    page: Page
    conversation_id: Optional[str] = None
    project_id: Optional[int] = None
    graph_id: Optional[int] = None
    workflow_id: Optional[int] = None


def resolve_page_context(path: str) -> PageContext:
    """Map a client pathname to the page it shows and the ids it names."""
    for pattern, key in _ROUTES:
        match = pattern.match(path)
        if not match:
            continue
        groups = match.groupdict()
        return PageContext(
            path=path,
            page=PAGES[key or groups["page"]],
            conversation_id=groups.get("conversation_id"),
            **{
                field: int(groups[field])
                for field in ("project_id", "graph_id", "workflow_id")
                if groups.get(field)
            },
        )
    return PageContext(path=path, page=PAGES["other"])


def describe_page_context(context: PageContext) -> str:
    """The system-prompt lines telling the model where the user is."""
    lines = [
        f"The user is on the {context.page.title} page ({context.path}). "
        f"{context.page.summary}"
    ]
    if context.page.key in TOUR_PAGES:
        lines.append(f"Its tour key for start_page_tour is '{context.page.key}'.")
    else:
        lines.append("This page has no guided tour.")
    if context.conversation_id:
        lines.append(
            f"The open conversation's id is {context.conversation_id}; call "
            "get_conversation with it when the question is about this chat."
        )
    if context.project_id:
        lines.append(
            f"The open project's id is {context.project_id}; call get_project "
            "with it when the question is about this project."
        )
    if context.graph_id:
        lines.append(
            f"The open knowledge graph's id is {context.graph_id}; find it in "
            "list_my_graphs when the question is about this graph."
        )
    if context.workflow_id:
        lines.append(
            f"The open workflow's id is {context.workflow_id}; find it in "
            "list_my_workflows when the question is about this workflow."
        )
    return "\n".join(lines)
