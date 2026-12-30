"""How a model asks for a provider tool that is held back.

A provider runs its web search, page reads and code inside its own request, where
DARE cannot stop it to ask the user. So the tool itself is held back, and the model
gets a function that DARE runs instead: that call can wait for the user, and an
approval releases the real tool for the rest of the reply.
"""

from dataclasses import dataclass
from typing import Any, Dict, Sequence

from conversations.constants import ProviderTool


# DARE's own turn type; no provider sees it as it is.
TOOL_RELEASE_ROLE = "tool_release"


def _request_function(
    name: str, description: str, argument: str, argument_description: str
) -> Dict[str, Any]:
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": (
                f"{description} The user is asked first. Once they allow it, the "
                "real tool becomes available and you carry on in this same reply."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    argument: {"type": "string", "description": argument_description}
                },
                "required": [argument],
            },
        },
    }


REQUEST_FUNCTIONS: Dict[str, Dict[str, Any]] = {
    ProviderTool.WEB_SEARCH: _request_function(
        "use_web_search",
        "Search the web. Call this whenever the request needs current or looked-up "
        "facts, rather than answering from memory.",
        "query",
        "What you want to look up",
    ),
    ProviderTool.WEB_FETCH: _request_function(
        "use_web_fetch",
        "Open a web page or PDF from its link and read it.",
        "url",
        "The link you want to open",
    ),
    ProviderTool.CODE_SANDBOX: _request_function(
        "use_code_sandbox",
        "Run Python, for calculations, data and the files in this chat. Call this "
        "whenever the request asks for code to be run.",
        "task",
        "What the code will do, in one short sentence",
    ),
}

# The provider tool each request function asks for.
REQUESTED_TOOLS: Dict[str, str] = {
    function["function"]["name"]: tool for tool, function in REQUEST_FUNCTIONS.items()
}

# Read by a model that asks for a tool this turn does not hold back: it already has
# it, or cannot have it.
NOTHING_TO_ASK_NOTE = (
    "Nothing to ask for: use the tool itself if you have it, or answer without it."
)


@dataclass(frozen=True)
class HeldTool:
    """A provider tool kept back, and how to use it once it is released."""

    definition: Dict[str, Any]
    guidance: str = ""

    def release_note(self, tool: str) -> str:
        note = (
            f"Allowed for this reply: {ProviderTool(tool).label} is available to you "
            "now. Use it for what you asked, then answer from what it returns."
        )
        return f"{note}\n\n{self.guidance}" if self.guidance else note


def build_tool_release_turn(definitions: Dict[str, Dict[str, Any]]) -> Dict[str, Any]:
    """Turn from which on the model may use these held-back provider tools.

    It stands where the user allowed them and holds the tools' definitions: until
    then the provider has not heard of them, so the model cannot call them early.
    """
    return {"role": TOOL_RELEASE_ROLE, "content": "", "tools": definitions}


def released_tools(messages: Sequence[Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
    """The definitions of the tools released so far, by ``ProviderTool``."""
    return {
        tool: definition
        for message in messages
        if message.get("role") == TOOL_RELEASE_ROLE
        for tool, definition in message["tools"].items()
    }
