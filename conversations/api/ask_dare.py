"""What Ask DARE is told about chats and panel briefs beyond their API."""

from conversations.constants import RAG_MODE_NAMES, RagMode
from mcp.domain.ask_dare import (
    NOT_OFFERED,
    Effect,
    Input,
    Kind,
    Note,
    choice,
    many,
    number,
    one,
    switch,
    text,
    told,
)

_SHOWN = ("conversation_id", "title")
_SOURCES = {
    "selected_file_ids": many(
        Kind.FILE,
        "Files the chat reads in full. Best for one or a few short documents.",
        "Reads in full",
    ),
    "selected_embedding_ids": many(
        Kind.FILE,
        "Files the chat searches for the passages that matter. Best for long or "
        "many documents; they must be processed.",
        "Searches in",
    ),
    "selected_graph_ids": many(
        Kind.GRAPH, "Knowledge graphs the chat searches.", "Uses graph", limit=5
    ),
    "rag_mode": choice(
        "How it searches the files in selected_embedding_ids. naive is Fast: one "
        "lookup. advanced is Thorough: looks wider, keeps the best; the usual one. "
        "agentic is Autonomous: the model searches again until it has enough. A "
        "knowledge graph brings a search of its own, so leave this out with one.",
        "How it searches",
        (RagMode.NAIVE, RagMode.ADVANCED, RagMode.AGENTIC),
        names=RAG_MODE_NAMES,
    ),
}
# A chat searches by graph exactly while it has one, as the source picker does.
_GRAPH_SEARCH = {
    "selected_graph_ids": ({"rag_mode": "graph"}, {"rag_mode": "advanced"})
}
_TOOLS = {
    "web_search_enabled": told("Let the model search the web.", "Web search"),
    "web_fetch_enabled": told("Let the model open web pages.", "Read web pages"),
    "artifacts_enabled": told(
        "Lets the model draw and make things: diagrams, charts, timelines, pages, "
        "slides, documents. Off, it can only write text.",
        "Visuals and files",
    ),
    "code_sandbox_enabled": told("Let the model run code.", "Run code"),
    "image_generation_enabled": told("Let the model make images.", "Images"),
}
_QUESTION = {
    "question": text(
        "What the user wants to ask or have made, in their own words. It waits in the "
        "chat's message box for them to review and send.",
        "Your question",
        max_length=4000,
        for_page=True,
    )
}
_PROMPT = {
    "prompt_id": told("Prompt the chat follows, from search_my_prompts.", "Prompt")
}

CHATS = {
    "create": Note(
        name="start_chat",
        does="Open a new chat that is ready to go: files or a knowledge graph picked, "
        "tools on, and the user's question waiting in the message box for them to "
        "send. Use it whenever they want to ask about, summarise or work with the "
        "content of a document, or to start something you cannot do in this panel.",
        words="new conversation ask about file document summarize read discuss",
        title="Start a chat: “{title}”",
        button="Start chat",
        inputs={
            "title": told("Short title for the chat.", required=True),
            **_QUESTION,
            **_SOURCES,
            **_PROMPT,
            "selected_model": Input(
                {
                    "type": "integer",
                    "description": "Model_ref from list_my_models, only when they name "
                    "a model. Left out, the chat uses the one they used last.",
                },
                "Model",
                kind=Kind.MODEL,
                usual=True,
            ),
            "project": told("Project to file the chat in.", "Project"),
            **_TOOLS,
        },
        implies=_GRAPH_SEARCH,
        goes_there=True,
    ),
    "partial_update": Note(
        does="Set up a chat the user already has: its title, prompt, sources, tools or "
        "model settings, and a question for its message box. Use it for the open chat, "
        "also to have something drawn or made from what it says. Send only what should "
        "change; a list of sources replaces the one it has.",
        words="change rename title conversation settings temperature web search tools "
        "turn on ask question this chat draw make slides",
        title="Set up the chat “{conversation_id}”",
        inputs={
            **_QUESTION,
            "title": told("New title, only when they ask to rename it.", "New title"),
            **_PROMPT,
            **_SOURCES,
            **_TOOLS,
            "memory_enabled": told("Let the chat use the user's memories.", "Memory"),
            "temperature": number(
                "0 is steady, 1 or more is varied.", "Temperature", 0, 2, whole=False
            ),
            "effort": choice(
                "How long the model thinks.",
                "Effort",
                ("low", "medium", "high", "xhigh", "max"),
            ),
            "max_tokens": number(
                "Longest reply, thinking included.", "Max tokens", 256, 65_536
            ),
            "history_limit": number(
                "Earlier messages sent with each question.", "Chat history", 0, 100
            ),
        },
        implies=_GRAPH_SEARCH,
        reads_as={"prompt_id": "prompt.id"},
    ),
    "apply_agent": Note(
        name="apply_agent_to_chat",
        does="Give a chat an agent's whole setup: model, prompt, sources and tools. It "
        "replaces the chat's own setup.",
        words="switch agent conversation setup",
        title="Use the agent “{agent}” in “{conversation_id}”",
        button="Use agent",
        inputs={"agent": one(Kind.AGENT)},
    ),
    "toggle_favorite": Note(
        name="set_chat_favorite",
        does="Mark a chat as a favorite, or take the mark off.",
        words="star pin favourite conversation unfavorite",
        title="Change favorite: “{conversation_id}”",
        inputs={
            "is_favorite": switch(
                "Whether it is a favorite.", "Favorite", required=True
            )
        },
        flips="is_favorite",
        shows=(*_SHOWN, "is_favorite"),
    ),
    "clone_conversation": Note(
        name="copy_chat",
        does="Make a copy of a chat with its messages and setup.",
        words="duplicate clone conversation",
        effect=Effect.ADDS,
        title="Copy the chat “{conversation_id}”",
        button="Copy chat",
        inputs={},
    ),
    "publish_conversation": Note(
        name="publish_chat",
        does="Publish a chat, so that everyone on DARE can find, read and copy it, or "
        "take it back to private.",
        notice="Everyone on DARE can find, read and copy a public chat, and ask about "
        "its files.",
        words="public link share unpublish private conversation",
        effect=Effect.SHARES,
        title="Change who can read “{conversation_id}”",
        inputs={
            "is_published": switch(
                "True to publish, false to make it private.", "Public", required=True
            )
        },
        flips="is_published",
        shows=(*_SHOWN, "is_published"),
    ),
    "list_messages": Note(
        name="read_chat",
        does="Read the latest messages of one chat, to summarise it or answer about "
        "it.",
        words="conversation messages transcript history what did we say",
        shows=("sender_name", "message", "created_at"),
        newest_last=True,
    ),
    "list_artifacts": Note(
        name="list_chat_artifacts",
        does="The visuals, pages, slides and documents made in one chat. Rows with "
        "the same title are versions of one thing.",
        words="conversation artifact files created output",
        shows=("id", "title", "kind", "version", "created_at"),
    ),
    # list_my_conversations and get_conversation answer the first two.
    "list": NOT_OFFERED,
    "retrieve": NOT_OFFERED,
    "artifact_detail": NOT_OFFERED,
    "export_pdf": NOT_OFFERED,
    # The page itself needs these. The user copies what others published there.
    "attach_files": NOT_OFFERED,
    "create_snippet_artifact": NOT_OFFERED,
    "fork_conversation": NOT_OFFERED,
    "update_sort_order": NOT_OFFERED,
}

_ROLES = {
    "responder": told("What every model answering is told.", "Responders"),
    "evaluator": told("What the evaluator is told.", "Evaluator"),
    "chairman": told("What the chairman is told.", "Chairman"),
    "angles": told("One angle for each responder, in order.", "Angles"),
}

PANEL_BRIEFS = {
    "list": Note(
        does="The user's saved briefs: what each model is told when several answer as "
        "a panel or council.",
        words="ensemble council roles presets",
        shows=("id", "name", "responder", "evaluator", "chairman", "angles"),
    ),
    "create": Note(
        does="Save a brief for a panel or council: what each role is told, and an "
        "angle for each responder.",
        words="ensemble council roles preset new",
        title="Save the panel brief “{name}”",
        button="Save brief",
        inputs={"name": told("Short name.", required=True), **_ROLES},
    ),
    "partial_update": Note(
        does="Change one of the user's saved panel briefs.",
        words="ensemble council roles preset edit",
        title="Change the panel brief “{brief_id}”",
        inputs={"name": told("New name.", "New name"), **_ROLES},
    ),
    "retrieve": NOT_OFFERED,
}
