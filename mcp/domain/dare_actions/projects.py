from mcp.domain.dare_actions.types import (
    Action,
    Effect,
    Kind,
    choice,
    one,
    switch,
    text,
)

AREA = "Projects"
_PROJECT = "/api/projects/{project_id}/"
_PAGE = "/projects/{project_id}"
_THE_PROJECT = one(Kind.PROJECT, "Id from list_my_projects.")
_SHOWN = ("id", "name")
PROJECT_COPIES = (
    "A copy brings the project's files, instructions and workflows. Your chats and "
    "memories stay yours."
)

ACTIONS = (
    Action(
        name="change_project",
        area=AREA,
        effect=Effect.CHANGES,
        method="PATCH",
        path=_PROJECT,
        does="Change a project's name, description or the settings its new chats start "
        "with. To add or remove files and chats, use propose_changes.",
        title="Change the project “{project_id}”",
        words="rename edit settings defaults",
        inputs={
            "project_id": _THE_PROJECT,
            "name": text("New name.", "New name", max_length=120),
            "description": text("New description.", "About", max_length=500),
            "web_search_enabled": switch("New chats search the web.", "Web search"),
            "artifacts_enabled": switch(
                "New chats draw and make visuals, pages, slides and documents.",
                "Visuals and files",
            ),
            "memory_enabled": switch("New chats use memories.", "Memory"),
            "memory_scope": choice(
                "Which memories its chats may use: all, or only this project's.",
                "Memories",
                ("all", "project"),
            ),
            "source_mode": choice(
                "How its chats use the project's files: search them, or read them in "
                "full.",
                "Files are",
                ("search", "full"),
            ),
        },
        shows=_SHOWN,
        puts_back=True,
        opens=_PAGE,
    ),
    Action(
        name="set_project_instructions",
        area=AREA,
        effect=Effect.CHANGES,
        method="PATCH",
        path=_PROJECT,
        does="Write the instructions every chat in a project follows, in place of the "
        "ones it has.",
        title="Set the instructions of “{project_id}”",
        button="Set instructions",
        words="prompt system guide tone rules",
        inputs={
            "project_id": _THE_PROJECT,
            "instructions": text(
                "The whole new text.", "Instructions", max_length=20_000, required=True
            ),
        },
        shows=_SHOWN,
        opens=_PAGE,
    ),
    Action(
        name="copy_project",
        area=AREA,
        effect=Effect.ADDS,
        method="POST",
        path=_PROJECT + "clone/",
        does="Make a copy of one of the user's projects.",
        title="Copy the project “{project_id}”",
        button="Copy project",
        words="duplicate clone",
        inputs={"project_id": _THE_PROJECT},
        shows=_SHOWN,
        opens="/projects/{id}",
    ),
    Action(
        name="publish_project",
        area=AREA,
        effect=Effect.SHARES,
        method="PATCH",
        path=_PROJECT,
        does="Open a project to everyone on DARE to copy, or take it back to private.",
        title="Change who can copy “{project_id}”",
        notice=PROJECT_COPIES,
        words="public share unpublish private",
        inputs={
            "project_id": _THE_PROJECT,
            "is_published": switch(
                "True to publish, false to make it private.", "Public", required=True
            ),
        },
        shows=(*_SHOWN, "is_published"),
        puts_back=True,
        opens=_PAGE,
    ),
    Action(
        name="browse_published_projects",
        area=AREA,
        effect=Effect.READS,
        method="GET",
        path="/api/projects/published/",
        does="Projects other people opened to everyone, which the user can copy on the "
        "Projects page.",
        words="public templates examples community",
        shows=("id", "name", "description", "updated_at"),
    ),
)
