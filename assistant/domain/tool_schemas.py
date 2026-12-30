"""What the model reads of the assistant's tools, in OpenAI's format. Their arguments
are checked against it before a tool runs."""

from typing import Dict

from assistant.constants import (
    AGENT_MAX_MODEL_OPTIONS,
    LIST_CONVERSATIONS_MAX_LIMIT,
    LIST_FILES_MAX_LIMIT,
    MAX_NEXT_STEPS,
    NEXT_STEP_MAX_LENGTH,
    NEXT_STEP_OUTCOME_MAX_LENGTH,
    PLAN_MAX_ACTIONS,
    PLAN_MAX_ITEMS,
    PLANNED_TYPES,
    PROPOSE_CHANGES,
    SEARCH_PLATFORM_DOCS,
    TOUR_PAGES,
    AgentTool,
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


SEARCH_PLATFORM_DOCS_TOOL = _function(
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


GET_ACCOUNT_OVERVIEW_TOOL = _function(
    "get_account_overview",
    "The user's dashboard numbers: counts of conversations, messages, "
    "files, prompts, lifetime tokens, plus their DARE wallet balance and "
    "which wallet chat is billed to.",
    {},
)


LIST_MY_FILES_TOOL = _function(
    "list_my_files",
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
            "maximum": LIST_FILES_MAX_LIMIT,
            "description": "How many files to return (default 20).",
        },
        "with_start": {
            "type": "boolean",
            "description": "Also return the first lines of each file.",
        },
    },
)


GET_CONVERSATION_TOOL = _function(
    "get_conversation",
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


GET_PROJECT_TOOL = _function(
    "get_project",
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


LIST_MY_PROJECTS_TOOL = _function(
    "list_my_projects",
    "Every one of the user's personal projects: id, name, description and "
    "counts of its chats, files and folders.",
    {},
)


LIST_MY_CONVERSATIONS_TOOL = _function(
    "list_my_conversations",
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


LIST_MY_MODELS_TOOL = _function(
    "list_my_models",
    "The chat models the user can use right now, from the wallet that "
    "pays for their chats (their LiteLLM gateway models when that wallet "
    "is a gateway). Recommended models come first, each with "
    "recommended_as: quality (newest flagship GPT), balanced (newest Gemini "
    "Flash) or budget (cheapest good option), all within the price limit "
    "for agents. Per model: model_ref (pass to create_agent), name, "
    "recommended_as, output price in USD per million tokens (null when "
    "unknown), whether it accepts images and can search the web, and which other "
    "tools an agent with it can have.",
    {},
)


SEARCH_MY_PROMPTS_TOOL = _function(
    "search_my_prompts",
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


LIST_MY_GRAPHS_TOOL = _function(
    "list_my_graphs",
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


LIST_MY_WORKFLOWS_TOOL = _function(
    "list_my_workflows",
    "The user's workflows, most recently changed first: id, title, number "
    "of steps, and the last run's status, progress and error.",
    {},
)


LIST_MY_RESEARCH_TOOL = _function(
    "list_my_research",
    "The user's research projects, most recently changed first: id, title, "
    "question, findings waiting in the Review Inbox, and the last agent "
    "run's role, status and error.",
    {},
)


LIST_MY_CONNECTIONS_TOOL = _function(
    "list_my_connections",
    "The outside services (MCP integrations) the user has connected, each "
    "with its last call and that call's error, and the names of services "
    "they could still connect.",
    {},
)


GET_USAGE_BREAKDOWN_TOOL = _function(
    "get_usage_breakdown",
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
                        "minLength": 1,
                        "type": "string",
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
                "this task; prompt_id 0 when none clearly fits."
            ),
            "properties": {
                "prompt_id": {"type": "integer"},
                "why": {
                    "type": "string",
                    "description": "One sentence on why this prompt fits the task.",
                },
            },
            "required": ["prompt_id", "why"],
        },
        "enable_web_search": {"type": "boolean"},
        "web_search_why": {
            "type": "string",
            "description": (
                "When web search is on: one sentence on what the agent will look "
                "up for this task, such as the official documentation."
            ),
        },
        "tools": {
            "type": "array",
            "items": {"type": "string", "enum": AgentTool.values},
            "description": (
                "Other tools it has on: web_fetch_enabled opens web pages, "
                "code_sandbox_enabled runs Python on files, artifacts_enabled makes "
                "visuals, slides and documents."
            ),
        },
    },
    "required": ["options", "enable_web_search"],
}


PROPOSE_CHANGES_TOOL = _function(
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
    "- reprocess_files: file_ids. Reads the stored files again from the start.\n"
    "- create_agent: name=agent name, agent={options (1-3 models, each "
    "with why), enable_web_search, web_search_why, optional tools, optional prompt "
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
                    "file_ids": {
                        "type": "array",
                        "items": {"type": "integer"},
                        "maxItems": PLAN_MAX_ITEMS,
                    },
                    "conversation_ids": {
                        "type": "array",
                        "items": {"type": "string"},
                        "maxItems": PLAN_MAX_ITEMS,
                    },
                    "agent": _AGENT_SCHEMA,
                },
                "required": ["type"],
            },
        },
    },
    required=("summary", "actions"),
)


SEARCH_ACTIONS_TOOL = _function(
    "search_actions",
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


RUN_ACTION_TOOL = _function(
    "run_action",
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
    required=("name",),
)


LIST_SUGGESTIONS_TOOL = _function(
    "list_suggestions",
    "What DARE noticed in the user's account that needs attention or could work "
    "better: failures, things waiting for them, files, graphs, chats, prompts, "
    "agents and workflows they could get more out of, a low balance. It covers every "
    "page, whichever one they are on. Use it when they ask what to do next, what you "
    "can suggest for a page or a part of DARE, what needs attention or how to get "
    "more out of DARE. An empty list means nothing stands out. request is how "
    "the user would ask for it: put it in a few words for offer_next_steps, and when "
    "it holds a text to save, prepare that with run_action instead.",
    {
        "conversation_id": {
            "type": "string",
            "description": "The open chat's id, when they ask about that chat.",
        }
    },
)


OFFER_NEXT_STEPS_TOOL = _function(
    "offer_next_steps",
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


START_PAGE_TOUR_TOOL = _function(
    "start_page_tour",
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
