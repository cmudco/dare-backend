"""Where a moment falls relative to an assessment's window."""

from datetime import datetime

from assessments.constants import AssessmentPhase


def phase_at(starts_at: datetime, ends_at: datetime, now: datetime) -> AssessmentPhase:
    """The window is half-open: it runs from ``starts_at`` up to, not including, ``ends_at``."""
    if now < starts_at:
        return AssessmentPhase.UPCOMING
    if now < ends_at:
        return AssessmentPhase.RUNNING
    return AssessmentPhase.ENDED
