"""The actions of the DARE MCP.

Everything an agent may do in DARE for a user is listed here, and nothing else
can be run. Deleting, payments, account settings, credentials and the user's
interaction mode are left out on purpose.
"""

from mcp.domain.dare_actions import (
    agents,
    chats,
    files,
    graphs,
    more,
    projects,
    prompts,
    sharing,
    workflows,
)
from mcp.domain.dare_actions.types import Action

ACTIONS = {
    action.name: action
    for area in (
        chats,
        files,
        graphs,
        projects,
        prompts,
        agents,
        workflows,
        sharing,
        more,
    )
    for action in area.ACTIONS
}

__all__ = ["ACTIONS", "Action"]
