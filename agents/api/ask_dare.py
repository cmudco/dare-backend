"""What Ask DARE is told about agents beyond their API."""

from mcp.domain.ask_dare import NOT_OFFERED, Effect, Kind, Note, choice, number, told

AGENTS = {
    "list": Note(
        does="The user's agents (saved chat setups) with their model, prompt and "
        "tools.",
        words="saved setups assistants",
        inputs={},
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
    "simple_update": Note(
        name="change_agent",
        does="Change one of the user's agents. Send only what should change; a list of "
        "files replaces the one it has. To make a new agent, use propose_changes.",
        words="edit update rename settings",
        title="Change the agent “{agent_id}”",
        inputs={
            "name": told("New name.", "New name"),
            "description": told(
                "New description.",
                "About",
            ),
            "prompt": told("Prompt it follows.", "Prompt"),
            "content_files": told(
                "Files it reads in full.", "Reads in full", kind=Kind.FILE
            ),
            "embedding_files": told(
                "Files it searches.", "Searches in", kind=Kind.FILE
            ),
            "enable_web_search": told("It searches the web.", "Web search"),
            "web_fetch_enabled": told("It opens web pages.", "Read web pages"),
            "artifacts_enabled": told(
                "It draws and makes visuals, pages, slides and documents.",
                "Visuals and files",
            ),
            "code_sandbox_enabled": told("It runs code.", "Run code"),
            "memory_enabled": told("It uses memories.", "Memory"),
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
    ),
    "clone_agent": Note(
        name="copy_agent",
        does="Make a copy of one of the user's agents.",
        words="duplicate clone",
        effect=Effect.ADDS,
        title="Copy the agent “{agent_id}”",
        button="Copy agent",
        inputs={},
    ),
    # list_agents says it all, propose_changes makes one, and a plain update leaves
    # the user with a second version.
    "retrieve": NOT_OFFERED,
    "search": NOT_OFFERED,
    "create": NOT_OFFERED,
    "partial_update": NOT_OFFERED,
}
