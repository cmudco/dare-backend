"""The tools DARE itself offers to models, by name."""

from dataclasses import dataclass
from typing import Any, Callable, Dict, Iterable, List, Optional

from artifacts.services.artifact_tools import ARTIFACT_TOOLS
from assistant.domain.tool_schemas import (
    get_account_overview_schema,
    get_conversation_schema,
    get_project_schema,
    get_usage_breakdown_schema,
    list_my_connections_schema,
    list_my_conversations_schema,
    list_my_files_schema,
    list_my_graphs_schema,
    list_my_models_schema,
    list_my_projects_schema,
    list_my_research_schema,
    list_my_workflows_schema,
    list_suggestions_schema,
    offer_next_steps_schema,
    propose_changes_schema,
    run_action_schema,
    search_actions_schema,
    search_my_prompts_schema,
    search_platform_docs_schema,
    start_page_tour_schema,
)
from conversations.constants import Provider
from core.services.tool_loop.tool import Tool


def get_search_documents_tool_openai() -> Dict:
    """Get search_documents tool definition in OpenAI format."""
    return {
        "type": "function",
        "function": {
            "name": "search_documents",
            "description": (
                "Search the user's attached documents and shared libraries for "
                "passages relevant to a query. Use this whenever the answer may "
                "depend on the attached sources — facts, quotes, definitions, "
                "data, or anything you are not certain about. Write a focused "
                "search query describing the information you need (not the "
                "user's message verbatim). Results are passages tagged [S1], "
                "[S2], ...; when you use a passage in your answer, cite it "
                "inline with its [S#] tag. If the question is general knowledge "
                "unrelated to the attached documents, answer directly without "
                "calling this tool."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "Focused natural-language search query describing the information needed.",
                    },
                    "top_k": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": 10,
                        "description": "Number of passages to retrieve. Omit to use the conversation's default.",
                    },
                },
                "required": ["query"],
            },
        },
    }


def search_tool_results_schema() -> Dict:
    """search_tool_results tool definition in OpenAI format."""
    return {
        "type": "function",
        "function": {
            "name": "search_tool_results",
            "description": (
                "Search the full text of results that tools returned earlier in "
                "this chat. Long results are dropped from the history, so look "
                "here before you run a tool again, and before you say that "
                "something is missing from what you read."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "Words likely to appear in the result.",
                    },
                    "tool_call_id": {
                        "type": "string",
                        "description": "Look only in this result.",
                    },
                    "offset": {
                        "type": "integer",
                        "description": (
                            "Read 8,000 characters in order from here, instead of "
                            "searching. Needs tool_call_id and no query. Use it "
                            "for the end of a list or a whole section."
                        ),
                    },
                },
            },
        },
    }


def get_search_sessions_tool_openai() -> Dict:
    """Get search_sessions tool definition in OpenAI format."""
    return {
        "type": "function",
        "function": {
            "name": "search_sessions",
            "description": (
                "Search the full transcript of this person's past "
                "conversations, word for word. ALWAYS use it when they ask "
                "about a past conversation in any form: what was said, "
                "discussed or decided; a rundown of a day or period ('what "
                "did we talk about yesterday / last week'); 'did I ever "
                "mention…'; or an exact quote ('what were my words'). The "
                "memories in your context are distilled summaries — they are "
                "NEVER the person's exact words and never a record of a "
                "specific conversation, so answering those questions without "
                "this search means guessing, and a wrong guess about their "
                "own words is worse than a moment's delay. Do not use it for "
                "what is true about them now; that is already provided."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": (
                            "Keywords likely to appear in the messages "
                            "themselves, not a question. Leave empty when the "
                            "person is asking about a period rather than a "
                            "topic, and use the dates alone."
                        ),
                    },
                    "since": {
                        "type": "string",
                        "description": (
                            "YYYY-MM-DD. Only search on or after this day. "
                            "Work it out from today's date: 'last week', "
                            "'in June', 'a couple of months ago'. Do NOT put "
                            "the period in `query` — searching for the words "
                            "'last week' finds messages that happen to say "
                            "'last week', not messages from last week."
                        ),
                    },
                    "until": {
                        "type": "string",
                        "description": (
                            "YYYY-MM-DD. Only search on or before this day. "
                            "Pair it with `since` to bound a period."
                        ),
                    },
                },
                "required": ["query"],
            },
        },
    }


@dataclass(frozen=True)
class RoutedTool:
    """A tool with a schema written by hand; ``ToolExecutionService`` knows how it runs.

    Declare a new tool as a ``Tool`` instead.
    """

    get_openai_schema: Callable[[], Dict[str, Any]]

    @property
    def openai_schema(self) -> Dict[str, Any]:
        return self.get_openai_schema()

    @property
    def claude_schema(self) -> Dict[str, Any]:
        function = self.openai_schema["function"]
        return {
            "name": function["name"],
            "description": function["description"],
            "input_schema": function["parameters"],
        }

    def recorded(self, arguments: Dict[str, Any]) -> Dict[str, Any]:
        return arguments


class DareToolRegistry:
    TOOLS: Dict[str, Tool | RoutedTool] = {
        **{tool.name: tool for tool in ARTIFACT_TOOLS},
        "search_documents": RoutedTool(get_search_documents_tool_openai),
        "search_sessions": RoutedTool(get_search_sessions_tool_openai),
        "search_tool_results": RoutedTool(search_tool_results_schema),
        "search_platform_docs": RoutedTool(search_platform_docs_schema),
        "get_account_overview": RoutedTool(get_account_overview_schema),
        "list_my_files": RoutedTool(list_my_files_schema),
        "list_my_conversations": RoutedTool(list_my_conversations_schema),
        "get_conversation": RoutedTool(get_conversation_schema),
        "get_project": RoutedTool(get_project_schema),
        "list_my_projects": RoutedTool(list_my_projects_schema),
        "list_my_models": RoutedTool(list_my_models_schema),
        "search_my_prompts": RoutedTool(search_my_prompts_schema),
        "list_my_graphs": RoutedTool(list_my_graphs_schema),
        "list_my_workflows": RoutedTool(list_my_workflows_schema),
        "list_my_research": RoutedTool(list_my_research_schema),
        "list_my_connections": RoutedTool(list_my_connections_schema),
        "get_usage_breakdown": RoutedTool(get_usage_breakdown_schema),
        "list_suggestions": RoutedTool(list_suggestions_schema),
        "propose_changes": RoutedTool(propose_changes_schema),
        "search_actions": RoutedTool(search_actions_schema),
        "run_action": RoutedTool(run_action_schema),
        "start_page_tour": RoutedTool(start_page_tour_schema),
        "offer_next_steps": RoutedTool(offer_next_steps_schema),
    }

    @classmethod
    def is_dare_tool(cls, name: str) -> bool:
        return name in cls.TOOLS

    @classmethod
    def recorded(
        cls, name: str, arguments: Optional[Dict[str, Any]]
    ) -> Optional[Dict[str, Any]]:
        """What the browser and the history get of a call, whoever's tool it is."""
        tool = cls.TOOLS.get(name)
        return tool.recorded(arguments) if tool and arguments else arguments

    @classmethod
    def schemas(cls, names: Iterable[str], provider: str) -> List[Dict[str, Any]]:
        """Claude has a format of its own; the other providers start from OpenAI's."""
        tools = [cls.TOOLS[name] for name in names]
        if provider == Provider.CLAUDE.value:
            return [tool.claude_schema for tool in tools]
        return [tool.openai_schema for tool in tools]
