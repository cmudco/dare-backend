"""Who takes part in which assessment, and which one is running for a user."""

from typing import Optional

from django.contrib.auth import get_user_model
from django.db import transaction
from django.db.models import Q, QuerySet
from django.utils import timezone

from assessments.constants import AssessmentPhase, JoinRefusal
from assessments.domain.window import phase_at
from assessments.models import Assessment, AssessmentEnrollment


class JoinRefused(Exception):
    def __init__(self, refusal: JoinRefusal):
        super().__init__(refusal.label)
        self.refusal = refusal


def joined_assessments(user) -> QuerySet:
    """Switched-on assessments the user takes part in.

    That is their own group's assessment plus any they enrolled in. A group's
    owner runs its assessment and is never a participant.
    """
    return (
        Assessment.objects.filter(is_active=True)
        .filter(Q(group_id=user.access_code_group_id) | Q(enrollments__user=user))
        .exclude(group__group_owner=user)
        .select_related("group__group_owner")
        .distinct()
    )


def open_assessments(user) -> QuerySet:
    """The user's assessments that have not ended, soonest first."""
    return (
        joined_assessments(user)
        .filter(ends_at__gt=timezone.now())
        .order_by("starts_at", "id")
    )


def upcoming_assessments(user) -> QuerySet:
    """The user's assessments that have not started, soonest first."""
    return open_assessments(user).filter(starts_at__gt=timezone.now())


def running_assessment_for(user) -> Optional[Assessment]:
    """The assessment locking the user right now, if any.

    The window test mirrors ``phase_at``. Overlapping assessments resolve to
    the one that started first.
    """
    return open_assessments(user).filter(starts_at__lte=timezone.now()).first()


def participants(assessment: Assessment) -> QuerySet:
    """Everyone the assessment locks: the group's members and enrolled students."""
    return (
        get_user_model()
        .objects.filter(
            Q(access_code_group_id=assessment.group_id)
            | Q(assessment_enrollments__assessment=assessment)
        )
        .exclude(pk=assessment.group.group_owner_id)
        .distinct()
    )


@transaction.atomic
def join_by_code(user, access_code: str) -> Assessment:
    """Enroll a signed-in user in the assessment behind ``access_code``.

    Joining twice, or joining the assessment of your own group, changes
    nothing and takes no seat.
    """
    assessment = (
        Assessment.objects.select_for_update()
        .select_related("group")
        .filter(is_active=True, group__access_code=access_code)
        .first()
    )
    if assessment is None:
        raise JoinRefused(JoinRefusal.NO_ASSESSMENT)
    group = assessment.group
    if group.group_owner_id == user.pk:
        raise JoinRefused(JoinRefusal.OWNER)
    if (
        user.access_code_group_id == group.pk
        or assessment.enrollments.filter(user=user).exists()
    ):
        return assessment
    phase = phase_at(assessment.starts_at, assessment.ends_at, timezone.now())
    if phase is AssessmentPhase.ENDED:
        raise JoinRefused(JoinRefusal.ENDED)
    if not group.use_code():
        raise JoinRefused(JoinRefusal.UNAVAILABLE)
    AssessmentEnrollment.objects.create(assessment=assessment, user=user)
    return assessment
