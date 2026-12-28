"""Model-facing definitions of the assistant's tools (OpenAI format).

Kept free of ORM imports so the DARE tool registry can import them.
"""

from typing import Dict

from assistant.constants import (
    AGENT_MAX_MODEL_OPTIONS,
    AGENT_REASON_MAX_LENGTH,
    GET_ACCOUNT_OVERVIEW,
    GET_CONVERSATION,
    GET_PROJECT,
    GET_USAGE_BREAKDOWN,
    LIST_CONVERSATIONS_MAX_LIMIT,
    LIST_MY_CONNECTIONS,
    LIST_MY_CONVERSATIONS,
    LIST_MY_FILES,
    LIST_MY_GRAPHS,
    LIST_MY_MODELS,
    LIST_MY_PROJECTS,
    LIST_MY_RESEARCH,
    LIST_MY_WORKFLOWS,
    LIST_SUGGESTIONS,
    MAX_NEXT_STEPS,
    MAX_REPLY_TOKENS,
    MIN_REPLY_TOKENS,
    NEXT_STEP_MAX_LENGTH,
    NEXT_STEP_OUTCOME_MAX_LENGTH,
    OFFER_NEXT_STEPS,
    PLAN_MAX_ACTIONS,
    PLANNED_TYPES,
    PROPOSE_CHANGES,
    RUN_ACTION,
    SEARCH_ACTIONS,
    SEARCH_MY_PROMPTS,
    SEARCH_PLATFORM_DOCS,
    START_PAGE_TOUR,
    TOUR_PAGES,
)
from billing.constants import USAGE_PERIOD_DAYS


def _function(name: str, description: str, properties: Dict, required=()) -> Dict:
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": {
                "type": "object",
                "properties": properties,
                "required": list(required),
            },
        },
    }


def search_platform_docs_schema() -> Dict:
    return _function(
        SEARCH_PLATFORM_DOCS,
        "Search DARE's official user documentation for passages about a "
        "feature, page, setting or how-to. Write a focused query naming the "
        "feature or task, not the user's message verbatim. Call it again "
        "with a different query if the first results miss.",
        {
            "query": {
                "type": "string",
                "description": "Focused search query about DARE.",
            }
        },
        required=("query",),
    )


def get_account_overview_schema() -> Dict:
    return _function(
        GET_ACCOUNT_OVERVIEW,
        "The user's dashboard numbers: counts of conversations, messages, "
        "files, prompts, lifetime tokens, plus their DARE wallet balance and "
        "which wallet chat is billed to.",
        {},
    )


def list_my_files_schema() -> Dict:
    return _function(
        LIST_MY_FILES,
        "The user's most recent files: id, name, ingestion status (processing, "
        "processed, failed, needs OCR), stage, error, tags and folders (an empty "
        "folder only shows in the list_folders action). Use it "
        "for questions like 'why isn't my file ready?'. One call with "
        "status='all' and limit=100 returns every file; never call it once "
        "per status. with_start=true adds how each file begins: use it "
        "whenever it matters what files are about, such as to describe, sort "
        "or tag them or to suggest what to do with them.",
        {
            "status": {
                "type": "string",
                "enum": ["all", "processing", "processed", "failed", "needs_ocr"],
                "description": "Files in this status; 'all' (default) returns every file in one call.",
            },
            "name_contains": {
                "type": "string",
                "description": "Only files whose name contains this text; empty for no filter.",
            },
            "limit": {
                "type": "integer",
                "minimum": 1,
                "maximum": 100,
                "description": "How many files to return (default 20).",
            },
            "with_start": {
                "type": "boolean",
                "description": "Also return the first lines of each file.",
            },
        },
    )


def get_conversation_schema() -> Dict:
    return _function(
        GET_CONVERSATION,
        "Settings and size of one of the user's conversations: title, chosen "
        "model and the model of the latest reply (with the full line-up when a "
        "panel or council answered), interaction mode, how it searches files, "
        "attached files, folders and knowledge graphs, enabled tools, connected "
        "services, message count, max_tokens (the longest a reply may be, "
        "thinking included), what it is waiting for the user to approve or "
        "run, and last_error: why the latest attempt to answer failed, or "
        "null when it went through.",
        {
            "conversation_id": {
                "type": "string",
                "description": "Conversation id from the page context.",
            }
        },
        required=("conversation_id",),
    )


def get_project_schema() -> Dict:
    return _function(
        GET_PROJECT,
        "One of the user's personal projects: name, instructions, default "
        "model and counts of its files, folders, libraries and chats. A project "
        "has no knowledge graphs of its own; its chats do.",
        {
            "project_id": {
                "type": "integer",
                "description": "Project id from the page context.",
            }
        },
        required=("project_id",),
    )


def list_my_projects_schema() -> Dict:
    return _function(
        LIST_MY_PROJECTS,
        "Every one of the user's personal projects: id, name, description and "
        "counts of its chats, files and folders.",
        {},
    )


def list_my_conversations_schema() -> Dict:
    return _function(
        LIST_MY_CONVERSATIONS,
        "The user's chats, newest first: conversation id, title, the project "
        "it is in (or none) and when it was last updated.",
        {
            "project": {
                "type": "string",
                "description": (
                    "'none' for chats outside any project, a project id for "
                    "that project's chats; omit for all chats."
                ),
            },
            "title_contains": {
                "type": "string",
                "description": "Only chats whose title contains this text.",
            },
            "limit": {
                "type": "integer",
                "minimum": 1,
                "maximum": LIST_CONVERSATIONS_MAX_LIMIT,
                "description": "How many chats to return (default 30).",
            },
        },
    )


def list_my_models_schema() -> Dict:
    return _function(
        LIST_MY_MODELS,
        "The chat models the user can use right now, from the wallet that "
        "pays for their chats (their LiteLLM gateway models when that wallet "
        "is a gateway). Recommended models come first, each with "
        "recommended_as: quality (newest flagship GPT), balanced (newest Gemini "
        "Flash) or budget (cheapest good option), all within the price limit "
        "for agents. Per model: model_ref (pass to create_agent), name, "
        "recommended_as, output price in USD per million tokens (null when "
        "unknown), and whether it accepts images and can search the web.",
        {},
    )


def search_my_prompts_schema() -> Dict:
    return _function(
        SEARCH_MY_PROMPTS,
        "Search the user's saved prompts (including ones cloned from the "
        "Prompts library) by keywords in their title or text, best match "
        "first: prompt_id, title and the start of the text.",
        {
            "query": {
                "type": "string",
                "description": (
                    "Keywords from the user's task, such as the course, "
                    "assignment name or tools, or the prompt title they gave."
                ),
            }
        },
        required=("query",),
    )


def list_my_graphs_schema() -> Dict:
    return _function(
        LIST_MY_GRAPHS,
        "The user's knowledge graphs, newest first: id, name, status, error, "
        "how many passages have been read, documents, documents added since "
        "relationships were last read, and relationship counts. Use it for "
        "questions like 'why isn't my graph finished?'. 'Waiting for cost "
        "approval' means the user must approve the price on the graph's "
        "Relationships tab; 'Entities and aliases ready' means names work and "
        "relationships have not been read yet. For the graphs one chat uses, "
        "call get_conversation.",
        {},
    )


def list_my_workflows_schema() -> Dict:
    return _function(
        LIST_MY_WORKFLOWS,
        "The user's workflows, most recently changed first: id, title, number "
        "of steps, and the last run's status, progress and error.",
        {},
    )


def list_my_research_schema() -> Dict:
    return _function(
        LIST_MY_RESEARCH,
        "The user's research projects, most recently changed first: id, title, "
        "question, findings waiting in the Review Inbox, and the last agent "
        "run's role, status and error.",
        {},
    )


def list_my_connections_schema() -> Dict:
    return _function(
        LIST_MY_CONNECTIONS,
        "The outside services (MCP integrations) the user has connected, each "
        "with its last call and that call's error, and the names of services "
        "they could still connect.",
        {},
    )


def get_usage_breakdown_schema() -> Dict:
    return _function(
        GET_USAGE_BREAKDOWN,
        "The user's tokens (with how many input tokens came from the providers' "
        "cheaper cache) and cost per model, and the estimated energy, carbon "
        "and water behind their replies, for a period. Costs marked as "
        "estimates were billed by a LiteLLM gateway, not DARE.",
        {
            "period": {
                "type": "string",
                "enum": ["all", *USAGE_PERIOD_DAYS],
                "description": "How far back to look (default all time).",
            }
        },
    )


_AGENT_SCHEMA = {
    "type": "object",
    "description": "create_agent only: the models to offer and whether to search the web.",
    "properties": {
        "description": {
            "type": "string",
            "description": "What the agent helps with, one or two sentences.",
        },
        "options": {
            "type": "array",
            "minItems": 1,
            "maxItems": AGENT_MAX_MODEL_OPTIONS,
            "description": "Models the user chooses between, best fit first.",
            "items": {
                "type": "object",
                "properties": {
                    "model_ref": {
                        "type": "string",
                        "description": "A model_ref from list_my_models.",
                    },
                    "why": {
                        "type": "string",
                        "maxLength": AGENT_REASON_MAX_LENGTH,
                        "description": (
                            "One sentence tying this model's strength and cost "
                            "to the user's task."
                        ),
                    },
                },
                "required": ["model_ref", "why"],
            },
        },
        "prompt": {
            "type": "object",
            "description": (
                "One of the user's prompts from search_my_prompts that fits "
                "this task; omit when none clearly fits."
            ),
            "properties": {
                "prompt_id": {"type": "integer"},
                "why": {
                    "type": "string",
                    "maxLength": AGENT_REASON_MAX_LENGTH,
                    "description": "One sentence on why this prompt fits the task.",
                },
            },
            "required": ["prompt_id", "why"],
        },
        "enable_web_search": {"type": "boolean"},
        "web_search_why": {
            "type": "string",
            "maxLength": AGENT_REASON_MAX_LENGTH,
            "description": (
                "When web search is on: one sentence on what the agent will look "
                "up for this task, such as the official documentation."
            ),
        },
    },
    "required": ["options", "enable_web_search", "web_search_why"],
}


def propose_changes_schema() -> Dict:
    return _function(
        PROPOSE_CHANGES,
        "Plan changes to the user's files, chats, projects and agents, and to "
        "the knowledge graphs their chats use. The plan "
        "is shown to the user as a card where each change can be applied and, "
        "except reprocess_files, undone. "
        "Use only ids from "
        "list_my_files and list_my_conversations, and project, folder, tag and graph "
        "names that exist (add_* and create_project may use new names). "
        "Deletes are recoverable with Undo. Send one complete plan with only what "
        "the user asked for; another plan in the same answer replaces it.\n"
        "Action types:\n"
        "- add_to_folder / remove_from_folder: name=folder, file_ids. add_to_folder "
        "makes a folder that does not exist yet, empty when it gets no file_ids.\n"
        "- add_tag / remove_tag: name=tag label, file_ids. add_tag makes a new tag "
        "in the same way.\n"
        "- delete_files: file_ids.\n"
        "- create_project: name, optional description. Only when they ask for a "
        "project; it is no folder.\n"
        "- add_to_project / remove_from_project: name=project, file_ids "
        "(project sources) and/or conversation_ids (chats). add_to_project "
        "creates the project if it does not exist.\n"
        "- delete_project: name=project; its chats return to the chat list.\n"
        "- delete_conversations: conversation_ids.\n"
        "- add_graph_to_chats / remove_graph_from_chats: name=graph name from "
        "list_my_graphs, conversation_ids. Projects cannot hold a graph; add it "
        "to the project's chats.\n"
        "- search_files_in_chats: conversation_ids. Their documents read in full are "
        "searched instead, which sends far fewer tokens.\n"
        "- set_max_tokens: conversation_ids, max_tokens. How long a reply in those "
        "chats may be, thinking included.\n"
        "- reprocess_files: file_ids. Reads the stored files again from the start.\n"
        "- create_agent: name=agent name, agent={options (1-3 models, each "
        "with why), enable_web_search, web_search_why, optional prompt "
        "{prompt_id, why}, description}. The user picks the model on the card.",
        {
            "summary": {
                "type": "string",
                "description": "The card's title, at most eight words, starting "
                "with a verb: 'Empty the six old folders'. The card lists the "
                "changes, so do not repeat them here.",
            },
            "actions": {
                "type": "array",
                "minItems": 1,
                "maxItems": PLAN_MAX_ACTIONS,
                "items": {
                    "type": "object",
                    "properties": {
                        "type": {
                            "type": "string",
                            "enum": list(PLANNED_TYPES),
                        },
                        "name": {
                            "type": "string",
                            "description": "Folder, tag, project, graph or agent name.",
                        },
                        "description": {
                            "type": "string",
                            "description": "New project description (create_project).",
                        },
                        "file_ids": {"type": "array", "items": {"type": "integer"}},
                        "conversation_ids": {
                            "type": "array",
                            "items": {"type": "string"},
                        },
                        "max_tokens": {
                            "type": "integer",
                            "minimum": MIN_REPLY_TOKENS,
                            "maximum": MAX_REPLY_TOKENS,
                            "description": "set_max_tokens only.",
                        },
                        "agent": _AGENT_SCHEMA,
                    },
                    "required": ["type"],
                },
            },
        },
        required=("summary", "actions"),
    )


def search_actions_schema() -> Dict:
    return _function(
        SEARCH_ACTIONS,
        "Find what you can look up or do in DARE for the user beyond your other "
        "tools: open a chat on a file, build a knowledge graph, write or edit a "
        "prompt, rename, copy, share, publish, read a chat or a workflow run, search "
        "inside files and past chats, what is new in DARE, and more. Returns the best matches with their "
        "inputs, and the names of all actions. Then call run_action.",
        {
            "query": {
                "type": "string",
                "description": "What the user wants done, in a few words.",
            }
        },
        required=("query",),
    )


def run_action_schema() -> Dict:
    return _function(
        RUN_ACTION,
        "Run one action from search_actions. An action whose effect is reads answers "
        "at once. Any other becomes a card that waits for the user to press its "
        "button, which the result names.",
        {
            "name": {
                "type": "string",
                "description": "Name exactly as search_actions gave it.",
            },
            "inputs": {
                "type": "object",
                "description": "The inputs that action asks for, with ids you looked "
                "up. Leave out what the user did not ask for.",
            },
        },
        required=("name", "inputs"),
    )


def list_suggestions_schema() -> Dict:
    return _function(
        LIST_SUGGESTIONS,
        "What DARE noticed across the user's account that needs attention or "
        "could work better: failures, things waiting for them, sources they keep "
        "picking again, a low balance. Use it when they ask what to do next, "
        "what needs attention or how to get more out of DARE. An empty list "
        "means nothing stands out.",
        {},
    )


def offer_next_steps_schema() -> Dict:
    return _function(
        OFFER_NEXT_STEPS,
        "Put a card under your answer that asks yes or no about something you can "
        "do for the user next; with several, they see one card after the other, the "
        "most useful first. A yes sends the request to you as their message. Call it "
        "in the same round as your last lookup, or on its own just before you answer. "
        "The card does the asking: do not repeat it in the answer, announce it or ask "
        "'Want me to?'.",
        {
            "steps": {
                "type": "array",
                "minItems": 1,
                "maxItems": MAX_NEXT_STEPS,
                "items": {
                    "type": "object",
                    "properties": {
                        "request": {
                            "type": "string",
                            "minLength": 1,
                            "maxLength": NEXT_STEP_MAX_LENGTH,
                            "description": "The card's title: a request in the user's "
                            "words, starting with a verb and naming their own thing, "
                            "in three to nine words, such as 'Make slides from this "
                            "plan'.",
                        },
                        "outcome": {
                            "type": "string",
                            "minLength": 1,
                            "maxLength": NEXT_STEP_OUTCOME_MAX_LENGTH,
                            "description": "What a yes leads to, in one short "
                            "sentence, and what stays as it is when that matters: "
                            "'Your 12 files stay in Sources; only the folders are "
                            "emptied.'",
                        },
                    },
                    "required": ["request", "outcome"],
                },
            }
        },
        required=("steps",),
    )


def start_page_tour_schema() -> Dict:
    return _function(
        START_PAGE_TOUR,
        "Start the guided on-screen tour of a DARE page for the user. Pass "
        "the current page's tour key from the page context unless they ask "
        "about another page, which the app then opens first. The tour starts "
        "when your answer finishes, so reply with one short sentence and do "
        "not describe the tour's steps.",
        {
            "page": {
                "type": "string",
                "enum": list(TOUR_PAGES),
                "description": "Tour key of the page to tour.",
            }
        },
        required=("page",),
    )
