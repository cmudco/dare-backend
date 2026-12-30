"""What Ask DARE is told about projects beyond their API."""

from mcp.domain.ask_dare import NOT_OFFERED, Effect, Note, told

_SHOWN = ("id", "name")

PROJECT_COPIES = (
    "A copy brings the project's files, instructions and workflows. Your chats and "
    "memories stay yours."
)

PROJECTS = {
    "partial_update": (
        Note(
            does="Change a project's name, description or the settings its new chats "
            "start with. To add or remove files and chats, use propose_changes.",
            words="rename edit settings defaults",
            title="Change the project “{project_id}”",
            inputs={
                "name": told("New name.", "New name"),
                "description": told("New description.", "About"),
                "web_search_enabled": told("New chats search the web.", "Web search"),
                "artifacts_enabled": told(
                    "New chats draw and make visuals, pages, slides and documents.",
                    "Visuals and files",
                ),
                "memory_enabled": told("New chats use memories.", "Memory"),
                "memory_scope": told(
                    "Which memories its chats may use: all, or only this project's.",
                    "Memories",
                ),
                "source_mode": told(
                    "How its chats use the project's files: search them, or read them "
                    "in full.",
                    "Files are",
                ),
            },
        ),
        Note(
            name="set_project_instructions",
            does="Write the instructions every chat in a project follows, in place of "
            "the ones it has.",
            words="prompt system guide tone rules",
            title="Set the instructions of “{project_id}”",
            button="Set instructions",
            inputs={
                "instructions": told(
                    "The whole new text.", "Instructions", required=True
                )
            },
            puts_back=False,
        ),
        Note(
            name="publish_project",
            does="Open a project to everyone on DARE to copy, or take it back to "
            "private.",
            words="public share unpublish private",
            effect=Effect.SHARES,
            title="Change who can copy “{project_id}”",
            notice=PROJECT_COPIES,
            inputs={
                "is_published": told(
                    "True to publish, false to make it private.",
                    "Public",
                    required=True,
                )
            },
            shows=(*_SHOWN, "is_published"),
        ),
    ),
    "clone": Note(
        name="copy_project",
        does="Make a copy of one of the user's projects.",
        words="duplicate clone",
        effect=Effect.ADDS,
        title="Copy the project “{project_id}”",
        button="Copy project",
        inputs={},
    ),
    "published": Note(
        name="browse_published_projects",
        does="Projects other people opened to everyone, which the user can copy on the "
        "Projects page.",
        words="public templates examples community",
        shows=("id", "name", "description", "updated_at"),
    ),
    # list_my_projects and get_project answer these; propose_changes makes one.
    "list": NOT_OFFERED,
    "retrieve": NOT_OFFERED,
    "create": NOT_OFFERED,
    "source_size": NOT_OFFERED,
}
