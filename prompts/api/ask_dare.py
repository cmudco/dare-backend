"""What Ask DARE is told about prompts beyond their API."""

from mcp.domain.ask_dare import NOT_OFFERED, Effect, Note, text, told

_CONTENT = "The whole prompt, ready to use."
_CONTENT_MAX = 50_000

PROMPTS = {
    "create": Note(
        does="Save a new prompt for the user to pick in chats, agents and projects. "
        "Write it in full from what they asked for; do not leave blanks for them.",
        words="new write template instructions save",
        button="Create prompt",
        inputs={
            "title": told("Short title.", required=True),
            "content": text(_CONTENT, "Prompt", max_length=_CONTENT_MAX, required=True),
        },
    ),
    "retrieve": Note(
        does="Read one of the user's prompts in full. Do this before editing it.",
        words="content show open",
        shows=("id", "title", "content", "version", "isPublished"),
    ),
    "simple_update": Note(
        name="edit_prompt",
        does="Change the title or the text of one of the user's prompts.",
        words="improve rewrite rename update",
        title="Edit the prompt “{prompt_id}”",
        button="Save changes",
        inputs={
            "title": told("New title.", "New title"),
            "content": text(_CONTENT, "New text", max_length=_CONTENT_MAX),
        },
    ),
    "clone_prompt": Note(
        name="copy_prompt",
        does="Make a copy of one of the user's prompts.",
        words="duplicate clone",
        effect=Effect.ADDS,
        title="Copy the prompt “{prompt_id}”",
        button="Copy prompt",
        inputs={},
    ),
    "publish_prompt": Note(
        does="Put one of the user's prompts in the public prompt library.",
        words="public library share everyone",
        effect=Effect.SHARES,
        title="Publish the prompt “{prompt_id}”",
        button="Publish",
        inputs={
            "description": text(
                "What it is for, one or two sentences.", "Description", max_length=1000
            )
        },
        shows=("id",),
        undone_by="unpublish/",
    ),
    "unpublish_prompt": Note(
        does="Take one of the user's prompts out of the public prompt library.",
        words="private remove library",
        title="Take “{prompt_id}” out of the library",
        button="Unpublish",
        inputs={},
        shows=(),
    ),
    # search_my_prompts finds them, and a plain update leaves a second version.
    "list": NOT_OFFERED,
    "partial_update": NOT_OFFERED,
}

LIBRARY = {
    "list": Note(
        name="browse_prompt_library",
        does="Prompts other people published, which the user can add to their own.",
        words="public templates examples community professor",
        shows=("id", "title", "description", "version"),
    ),
    "clone": Note(
        name="add_prompt_from_library",
        does="Copy a published prompt into the user's own prompts.",
        words="clone copy public",
        effect=Effect.ADDS,
        title="Add “{library_prompt_id}” to my prompts",
        button="Add prompt",
        inputs={},
    ),
}
