from typing import Mapping, Tuple

from mcp.domain.dare_actions.projects import PROJECT_COPIES
from mcp.domain.dare_actions.types import Action, Effect, Input, Kind, choice, one, text

AREA = "Sharing"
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
# What can be shared, and what the API calls it.
SHARED_AS: Mapping[Kind, str] = {
    Kind.CHAT: "conversation",
    Kind.PROMPT: "prompt",
    Kind.PROJECT: "project",
    Kind.WORKFLOW: "workflow",
}
_TYPES = tuple(SHARED_AS.values())
_ALSO_PASSED_ON = {
    Kind.CHAT: "They can ask about its files too.",
    Kind.PROJECT: PROJECT_COPIES,
}


def _share_actions(kind: Kind, content_type: str) -> Tuple[Action, Action]:
    item, notice = one(kind), _ALSO_PASSED_ON.get(kind, "")
    return (
        Action(
            name=f"share_{kind.value}",
            area=AREA,
            effect=Effect.SHARES,
            method="POST",
            path="/api/sharing/",
            does=f"Share one of the user's {kind.value}s with people by email. They "
            "can open it in DARE and make their own copy.",
            title=f"Share the {kind.value} “{{object_id}}”",
            button="Share",
            notice=notice,
            words="send email colleague student give",
            inputs={"object_id": item, "emails": _EMAILS, "message": _MESSAGE},
            sends={"content_type": content_type},
        ),
        Action(
            name=f"share_{kind.value}_with_group",
            area=AREA,
            effect=Effect.SHARES,
            method="POST",
            path="/api/sharing/share-with-group/",
            does=f"Share one of the user's {kind.value}s with everyone in their group.",
            title=f"Share the {kind.value} “{{object_id}}” with your whole group",
            button="Share",
            notice=notice,
            words="class course members everyone",
            inputs={"object_id": item, "message": _MESSAGE},
            sends={"content_type": content_type},
        ),
    )


ACTIONS = (
    *(action for item in SHARED_AS.items() for action in _share_actions(*item)),
    Action(
        name="list_shared_with_me",
        area=AREA,
        effect=Effect.READS,
        method="GET",
        path="/api/sharing/shared-with-me/",
        does="What other people shared with the user.",
        words="received inbox",
        inputs={"type": choice("Only this type.", "", _TYPES)},
        shows=(
            "content_type",
            "object_id",
            "entity_title",
            "shared_by_email",
            "message",
            "created_at",
        ),
    ),
    Action(
        name="list_shared_by_me",
        area=AREA,
        effect=Effect.READS,
        method="GET",
        path="/api/sharing/shared-by-me/",
        does="What the user shared, and with whom.",
        words="sent recipients who has access",
        inputs={"type": choice("Only this type.", "", _TYPES)},
        shows=(
            "content_type",
            "object_id",
            "entity_title",
            "shared_with_email",
            "is_group_share",
            "created_at",
        ),
    ),
    Action(
        name="get_my_group",
        area=AREA,
        effect=Effect.READS,
        method="GET",
        path="/api/sharing/my-group/",
        does="The group the user belongs to and its members.",
        words="class course members",
    ),
)
