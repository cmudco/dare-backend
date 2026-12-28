from mcp.domain.dare_actions.types import (
    Action,
    Effect,
    Kind,
    choice,
    many,
    number,
    one,
    switch,
    text,
)

AREA = "Agents"
_AGENT = "/api/agents/{agent_id}/"
_PAGE = "/templates/agents"
_THE_AGENT = one(Kind.AGENT, "Id from list_agents.")
_SHOWN = ("id", "name")

ACTIONS = (
    Action(
        name="list_agents",
        area=AREA,
        effect=Effect.READS,
        method="GET",
        path="/api/agents/",
        does="The user's agents (saved chat setups) with their model, prompt and tools.",
        words="saved setups assistants",
        shows=(
            "id",
            "name",
            "description",
            "model_name",
            "prompt_title",
            "rag_mode",
            "enable_web_search",
            "artifacts_enabled",
            "max_tokens",
            "content_files",
            "embedding_files",
        ),
    ),
    Action(
        name="change_agent",
        area=AREA,
        effect=Effect.CHANGES,
        method="PATCH",
        path=_AGENT + "simple-update/",
        does="Change one of the user's agents. Send only what should change; a list of "
        "files replaces the one it has. To make a new agent, use propose_changes.",
        title="Change the agent “{agent_id}”",
        words="edit update rename settings",
        inputs={
            "agent_id": _THE_AGENT,
            "name": text("New name.", "New name", max_length=255),
            "description": text("New description.", "About", max_length=1000),
            "prompt": one(Kind.PROMPT, "Prompt it follows.", "Prompt", required=False),
            "content_files": many(
                Kind.FILE, "Files it reads in full.", "Reads in full"
            ),
            "embedding_files": many(Kind.FILE, "Files it searches.", "Searches in"),
            "enable_web_search": switch("It searches the web.", "Web search"),
            "web_fetch_enabled": switch("It opens web pages.", "Read web pages"),
            "artifacts_enabled": switch(
                "It draws and makes visuals, pages, slides and documents.",
                "Visuals and files",
            ),
            "code_sandbox_enabled": switch("It runs code.", "Run code"),
            "memory_enabled": switch("It uses memories.", "Memory"),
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
        },
        record=_AGENT,
        shows=_SHOWN,
        puts_back=True,
        opens=_PAGE,
    ),
    Action(
        name="copy_agent",
        area=AREA,
        effect=Effect.ADDS,
        method="POST",
        path=_AGENT + "clone/",
        does="Make a copy of one of the user's agents.",
        title="Copy the agent “{agent_id}”",
        button="Copy agent",
        words="duplicate clone",
        inputs={"agent_id": _THE_AGENT},
        shows=_SHOWN,
        opens=_PAGE,
    ),
)
