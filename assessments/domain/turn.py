"""What an assessment does to a chat turn."""

from typing import AbstractSet, Any, Dict, Mapping, Optional

from assessments.constants import AssessmentFeature, TurnRefusal

# Keys of the validated chat payload a turn keeps. Every other key is dropped,
# so a payload field added later stays out of assessments until it is listed.
_PLAIN_CHAT_KEYS = frozenset(
    {
        "message",
        "sender_type",
        "message_id",
        "model_id",
        "temperature",
        "effort",
        "max_tokens",
        "history_limit",
        "images",
    }
)

_FEATURE_KEYS: Mapping[AssessmentFeature, AbstractSet[str]] = {
    AssessmentFeature.WEB_SEARCH: frozenset(
        {"web_search_enabled", "web_fetch_enabled"}
    ),
    AssessmentFeature.ARTIFACTS: frozenset(
        {
            "artifacts_enabled",
            "artifact_id",
            "artifact_action",
            "active_artifact_id",
            "target_artifact_id",
        }
    ),
    AssessmentFeature.IMAGE_GENERATION: frozenset(
        {"image_generation_enabled", "image_generation_settings"}
    ),
}


def turn_refusal(
    conversation_assessment_id: Optional[int], running_assessment_id: Optional[int]
) -> Optional[TurnRefusal]:
    """A turn runs only in a chat that belongs to whatever is running now.

    Both ids empty is ordinary chat. A chat from a finished assessment is
    closed, and during an assessment every other chat is locked.
    """
    if conversation_assessment_id == running_assessment_id:
        return None
    if running_assessment_id is None:
        return TurnRefusal.ENDED
    return TurnRefusal.LOCKED


def restrict_turn(
    message_data: Dict[str, Any],
    *,
    master_prompt: str,
    allowed_features: AbstractSet[str],
) -> None:
    """Reduce a chat payload, in place, to what the assessment allows."""
    kept = _PLAIN_CHAT_KEYS.union(
        *(
            keys
            for feature, keys in _FEATURE_KEYS.items()
            if feature in allowed_features
        )
    )
    for key in message_data.keys() - kept:
        del message_data[key]
    message_data["system_prompt"] = master_prompt
