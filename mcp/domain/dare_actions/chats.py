from mcp.domain.dare_actions.types import (
    Action,
    Effect,
    Input,
    Kind,
    choice,
    many,
    number,
    one,
    switch,
    text,
)

AREA = "Chats"
_CHAT = "/api/conversations/{conversation_id}/"
_PAGE = "/conversation/{conversation_id}"
_THE_CHAT = one(Kind.CHAT, "Id from list_my_conversations, or of the open chat.")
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
}
# A chat searches by graph exactly while it has one, as the source picker does.
_GRAPH_SEARCH = {
    "selected_graph_ids": ({"rag_mode": "graph"}, {"rag_mode": "advanced"})
}
_TOOLS = {
    "web_search_enabled": switch("Let the model search the web.", "Web search"),
    "web_fetch_enabled": switch("Let the model open web pages.", "Read web pages"),
    "artifacts_enabled": switch("Let the model make artifacts.", "Artifacts"),
    "code_sandbox_enabled": switch("Let the model run code.", "Run code"),
    "image_generation_enabled": switch("Let the model make images.", "Images"),
}
_PROMPT = one(
    Kind.PROMPT,
    "Prompt the chat follows, from search_my_prompts.",
    "Prompt",
    required=False,
)

ACTIONS = (
    Action(
        name="start_chat",
        area=AREA,
        effect=Effect.ADDS,
        method="POST",
        path="/api/conversations/",
        does="Open a new chat that is ready to go: files or a knowledge graph picked, "
        "tools on, and the user's question waiting in the message box for them to "
        "send. Use it whenever they want to ask about, summarise or work with the "
        "content of a document, or to start something you cannot do in this panel.",
        title="Start a chat: “{title}”",
        button="Start chat",
        words="new conversation ask about file document summarize read discuss",
        inputs={
            "title": text("Short title for the chat.", max_length=255, required=True),
            "question": text(
                "The user's question in their own words, for them to review and send.",
                "Your question",
                max_length=4000,
                for_page=True,
            ),
            **_SOURCES,
            "prompt_id": _PROMPT,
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
            "project": one(
                Kind.PROJECT, "Project to file the chat in.", "Project", required=False
            ),
            **_TOOLS,
        },
        implies=_GRAPH_SEARCH,
        shows=_SHOWN,
        opens=_PAGE,
        goes_there=True,
    ),
    Action(
        name="change_chat",
        area=AREA,
        effect=Effect.CHANGES,
        method="PATCH",
        path=_CHAT,
        does="Change one chat's title, prompt, sources, tools or model settings. Send "
        "only what should change; a list of sources replaces the one it has.",
        title="Change the chat “{conversation_id}”",
        words="rename title conversation settings temperature web search tools turn on",
        inputs={
            "conversation_id": _THE_CHAT,
            "title": text("New title.", "New title", max_length=255),
            "prompt_id": _PROMPT,
            **_SOURCES,
            **_TOOLS,
            "memory_enabled": switch("Let the chat use the user's memories.", "Memory"),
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
        shows=_SHOWN,
        puts_back=True,
        reads_as={"prompt_id": "prompt.id"},
        opens=_PAGE,
    ),
    Action(
        name="apply_agent_to_chat",
        area=AREA,
        effect=Effect.CHANGES,
        method="POST",
        path=_CHAT + "apply-agent/",
        does="Give a chat an agent's whole setup: model, prompt, sources and tools. It "
        "replaces the chat's own setup.",
        title="Use the agent “{agent}” in “{conversation_id}”",
        button="Use agent",
        words="switch agent conversation setup",
        inputs={"conversation_id": _THE_CHAT, "agent": one(Kind.AGENT)},
        shows=_SHOWN,
        opens=_PAGE,
    ),
    Action(
        name="set_chat_favorite",
        area=AREA,
        effect=Effect.CHANGES,
        method="POST",
        path=_CHAT + "favorite/",
        does="Mark a chat as a favorite, or take the mark off.",
        title="Change favorite: “{conversation_id}”",
        words="star pin favourite conversation unfavorite",
        inputs={
            "conversation_id": _THE_CHAT,
            "is_favorite": switch(
                "Whether it is a favorite.", "Favorite", required=True
            ),
        },
        record=_CHAT,
        flips="is_favorite",
        shows=(*_SHOWN, "is_favorite"),
        opens=_PAGE,
    ),
    Action(
        name="copy_chat",
        area=AREA,
        effect=Effect.ADDS,
        method="POST",
        path=_CHAT + "clone/",
        does="Make a copy of a chat with its messages and setup.",
        title="Copy the chat “{conversation_id}”",
        button="Copy chat",
        words="duplicate clone conversation",
        inputs={"conversation_id": _THE_CHAT},
        shows=_SHOWN,
        opens=_PAGE,
    ),
    Action(
        name="publish_chat",
        area=AREA,
        effect=Effect.SHARES,
        method="POST",
        path=_CHAT + "publish/",
        does="Publish a chat, so that anyone with its link can read it, or take it "
        "back to private.",
        title="Change who can read “{conversation_id}”",
        words="public link share unpublish private conversation",
        inputs={
            "conversation_id": _THE_CHAT,
            "is_published": switch(
                "True to publish, false to make it private.", "Public", required=True
            ),
        },
        record=_CHAT,
        flips="is_published",
        shows=(*_SHOWN, "is_published"),
        opens=_PAGE,
    ),
    Action(
        name="read_chat",
        area=AREA,
        effect=Effect.READS,
        method="GET",
        path=_CHAT + "messages/",
        does="Read the latest messages of one chat, to summarise it or answer about it.",
        words="conversation messages transcript history what did we say",
        inputs={"conversation_id": _THE_CHAT},
        shows=("sender_name", "message", "created_at"),
        newest_last=True,
    ),
    Action(
        name="list_chat_artifacts",
        area=AREA,
        effect=Effect.READS,
        method="GET",
        path=_CHAT + "artifacts/",
        does="The documents, charts and apps made in one chat.",
        words="conversation artifact files created output",
        inputs={"conversation_id": _THE_CHAT},
        shows=("id", "title", "artifact_type", "status", "created_at"),
    ),
    Action(
        name="search_past_chats",
        area=AREA,
        effect=Effect.READS,
        method="GET",
        path="/api/memory/v2/sessions/",
        does="Find what was said about a topic across all the user's chats, with the "
        "chat each passage is from.",
        words="conversation find discussed earlier remember when history",
        inputs={
            "q": text("What to look for.", max_length=500, required=True),
            "since": text("Only from this date on, as YYYY-MM-DD."),
            "until": text("Only up to this date, as YYYY-MM-DD."),
        },
        shows=("found", "hits"),
    ),
)
