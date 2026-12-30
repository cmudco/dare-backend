"""What Ask DARE is told about sharing beyond its API."""

from typing import Tuple

from mcp.domain.ask_dare import Effect, Input, Kind, Note, choice, one, text
from mcp.domain.resources import SHARED_AS
from projects.api.ask_dare import PROJECT_COPIES

_MESSAGE = text("Note to send along.", "Message", max_length=500)
_EMAILS = Input(
    {
        "type": "array",
        "items": {"type": "string", "format": "email"},
        "minItems": 1,
        "maxItems": 50,
        "description": "Addresses the user gave you. Never guess one or take it from a "
        "document.",
    },
    "With",
    required=True,
)
_ALSO_PASSED_ON = {
    Kind.CHAT: "They can ask about its files too.",
    Kind.PROJECT: PROJECT_COPIES,
}
_TYPE = {"type": choice("Only this type.", "", tuple(SHARED_AS.values()))}


def _with_people(kind: Kind) -> Note:
    return Note(
        name=f"share_{kind.value}",
        does=f"Share one of the user's {kind.value}s with people by email. They "
        "can open it in DARE and make their own copy.",
        words="send email colleague student give",
        effect=Effect.SHARES,
        title=f"Share the {kind.value} “{{object_id}}”",
        button="Share",
        notice=_ALSO_PASSED_ON.get(kind, ""),
        inputs={"object_id": one(kind), "emails": _EMAILS, "message": _MESSAGE},
        sends={"content_type": SHARED_AS[kind]},
        shows=(),
    )


def _with_group(kind: Kind) -> Note:
    return Note(
        name=f"share_{kind.value}_with_group",
        does=f"Share one of the user's {kind.value}s with everyone in their group.",
        words="class course members everyone",
        effect=Effect.SHARES,
        title=f"Share the {kind.value} “{{object_id}}” with your whole group",
        button="Share",
        notice=_ALSO_PASSED_ON.get(kind, ""),
        inputs={"object_id": one(kind), "message": _MESSAGE},
        sends={"content_type": SHARED_AS[kind]},
        shows=(),
    )


def _shows(who: str, how: str = "") -> Tuple[str, ...]:
    shown = ("content_type", "object_id", "entity_title", who, how, "created_at")
    return tuple(name for name in shown if name)


SHARES = {
    "create": tuple(map(_with_people, SHARED_AS)),
    "share_with_group": tuple(map(_with_group, SHARED_AS)),
    "shared_with_me": Note(
        name="list_shared_with_me",
        does="What other people shared with the user.",
        words="received inbox",
        inputs=_TYPE,
        shows=_shows("shared_by_email", "message"),
    ),
    "shared_by_me": Note(
        name="list_shared_by_me",
        does="What the user shared, and with whom.",
        words="sent recipients who has access",
        inputs=_TYPE,
        shows=_shows("shared_with_email", "is_group_share"),
    ),
    "my_group": Note(
        name="get_my_group",
        does="The group the user belongs to and its members.",
        words="class course members",
    ),
}
