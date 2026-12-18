"""What a running assessment changes for the student it locks."""

from typing import Any, Dict, Optional

from django.db.models import QuerySet

from assessments.constants import TurnRefusal
from assessments.domain.flags import restrict_flags
from assessments.domain.turn import restrict_turn, turn_refusal
from assessments.services.participation import running_assessment_for


def write_refusal(user, conversation) -> Optional[TurnRefusal]:
    """Why ``user`` may not write in ``conversation`` right now, if they may not."""
    running = _running_assessment(user)
    return turn_refusal(conversation.assessment_id, running.pk if running else None)


def gate_turn(
    user, conversation, message_data: Dict[str, Any]
) -> Optional[TurnRefusal]:
    """Hold a chat turn to the user's running assessment.

    Returns why the turn may not run. A turn that may run inside an assessment
    has ``message_data`` cut down to what the assessment allows.
    """
    running = _running_assessment(user)
    refusal = turn_refusal(conversation.assessment_id, running.pk if running else None)
    if refusal is None and running:
        restrict_turn(
            message_data,
            master_prompt=running.master_prompt,
            allowed_features=frozenset(running.allowed_features),
        )
    return refusal


def scope_to_running_assessment(
    queryset: QuerySet, user, *, field: str = "assessment"
) -> QuerySet:
    """During the user's assessment, keep only rows that belong to it."""
    running = running_assessment_for(user)
    return queryset.filter(**{field: running}) if running else queryset


def catalog_group(user):
    """The access code group whose model group decides the user's catalog."""
    running = running_assessment_for(user)
    return running.group if running else user.access_code_group


def assessment_group_id(user) -> Optional[int]:
    """The group whose assessment the user is sitting right now, if any."""
    running = running_assessment_for(user)
    return running.group_id if running else None


def gateway_key_allowed(user, key) -> bool:
    """During an assessment only its own group's gateway key may route a chat."""
    running = running_assessment_for(user)
    return running is None or key.source_group_id == running.group_id


def visible_flags(user, flags: Dict[str, bool]) -> Dict[str, bool]:
    """The user's feature flags as the browser should see them right now."""
    running = running_assessment_for(user)
    if running is None:
        return flags
    return restrict_flags(flags, frozenset(running.allowed_features))


def _running_assessment(user):
    """A public bot's chat has no user, and so no assessment."""
    return running_assessment_for(user) if user else None
