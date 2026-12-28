from mcp.domain.dare_actions.types import Action, Effect, Kind, one, text

AREA = "Prompts"
_PROMPT = "/api/prompts/{prompt_id}/"
_PAGE = "/templates/prompts"
_THE_PROMPT = one(Kind.PROMPT, "Id from search_my_prompts.")
_SHOWN = ("id", "title")
_CONTENT = "The whole prompt, ready to use."

ACTIONS = (
    Action(
        name="create_prompt",
        area=AREA,
        effect=Effect.ADDS,
        method="POST",
        path="/api/prompts/",
        does="Save a new prompt for the user to pick in chats, agents and projects. "
        "Write it in full from what they asked for; do not leave blanks for them.",
        title="Create the prompt “{title}”",
        button="Create prompt",
        words="new write template instructions save",
        inputs={
            "title": text("Short title.", max_length=255, required=True),
            "content": text(_CONTENT, "Prompt", max_length=50_000, required=True),
        },
        shows=_SHOWN,
        opens=_PAGE,
    ),
    Action(
        name="read_prompt",
        area=AREA,
        effect=Effect.READS,
        method="GET",
        path=_PROMPT,
        does="Read one of the user's prompts in full. Do this before editing it.",
        words="content show open",
        inputs={"prompt_id": _THE_PROMPT},
        shows=("id", "title", "content", "version", "isPublished"),
    ),
    Action(
        name="edit_prompt",
        area=AREA,
        effect=Effect.CHANGES,
        method="PATCH",
        path=_PROMPT + "simple-update/",
        does="Change the title or the text of one of the user's prompts.",
        title="Edit the prompt “{prompt_id}”",
        button="Save changes",
        words="improve rewrite rename update",
        inputs={
            "prompt_id": _THE_PROMPT,
            "title": text("New title.", "New title", max_length=255),
            "content": text(_CONTENT, "New text", max_length=50_000),
        },
        record=_PROMPT,
        shows=_SHOWN,
        puts_back=True,
        opens=_PAGE,
    ),
    Action(
        name="copy_prompt",
        area=AREA,
        effect=Effect.ADDS,
        method="POST",
        path=_PROMPT + "clone/",
        does="Make a copy of one of the user's prompts.",
        title="Copy the prompt “{prompt_id}”",
        button="Copy prompt",
        words="duplicate clone",
        inputs={"prompt_id": _THE_PROMPT},
        shows=_SHOWN,
        opens=_PAGE,
    ),
    Action(
        name="publish_prompt",
        area=AREA,
        effect=Effect.SHARES,
        method="POST",
        path=_PROMPT + "publish/",
        does="Put one of the user's prompts in the public prompt library.",
        title="Publish the prompt “{prompt_id}”",
        button="Publish",
        words="public library share everyone",
        inputs={
            "prompt_id": _THE_PROMPT,
            "description": text(
                "What it is for, one or two sentences.", "Description", max_length=1000
            ),
        },
        shows=("id",),
        undone_by=_PROMPT + "unpublish/",
        opens=_PAGE,
    ),
    Action(
        name="unpublish_prompt",
        area=AREA,
        effect=Effect.CHANGES,
        method="POST",
        path=_PROMPT + "unpublish/",
        does="Take one of the user's prompts out of the public prompt library.",
        title="Take “{prompt_id}” out of the library",
        button="Unpublish",
        record=_PROMPT,
        words="private remove library",
        inputs={"prompt_id": _THE_PROMPT},
        opens=_PAGE,
    ),
    Action(
        name="browse_prompt_library",
        area=AREA,
        effect=Effect.READS,
        method="GET",
        path="/api/library/",
        does="Prompts other people published, which the user can add to their own.",
        words="public templates examples community professor",
        shows=("id", "title", "description", "version"),
    ),
    Action(
        name="add_prompt_from_library",
        area=AREA,
        effect=Effect.ADDS,
        method="POST",
        path="/api/library/{library_prompt_id}/clone/",
        does="Copy a published prompt into the user's own prompts.",
        title="Add “{library_prompt_id}” to my prompts",
        button="Add prompt",
        words="clone copy public",
        inputs={
            "library_prompt_id": one(
                Kind.LIBRARY_PROMPT, "Id from browse_prompt_library."
            )
        },
        shows=_SHOWN,
        opens=_PAGE,
    ),
)
