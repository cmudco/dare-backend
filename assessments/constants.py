from django.db import models
from django.utils.translation import gettext_lazy as _

APP_NAME = "assessments"

ASSESSMENT_TITLE_MAX_LENGTH = 160
MASTER_PROMPT_MAX_LENGTH = 20000
STUDENT_NOTE_MAX_LENGTH = 2000

ASSESSMENT_LOCKED_CODE = "assessment_locked"
ASSESSMENT_LOCKED_MESSAGE = _("This is not available during your assessment.")


class AssessmentFeature(models.TextChoices):
    """What an instructor can allow on top of plain chat."""

    WEB_SEARCH = "web_search", _("Web search")
    ARTIFACTS = "artifacts", _("Artifacts")
    IMAGE_GENERATION = "image_generation", _("Image generation")


class TurnRefusal(models.TextChoices):
    """Why a chat turn may not run; the value is the socket error code."""

    LOCKED = "assessment_locked", _(
        "This chat is not part of your assessment. It unlocks when the assessment ends."
    )
    ENDED = "assessment_ended", _(
        "This chat's assessment is no longer running, so it takes no messages."
    )


class JoinRefusal(models.TextChoices):
    """Why a code did not add the student to an assessment."""

    NO_ASSESSMENT = "no_assessment", _("No assessment uses this code.")
    ENDED = "ended", _("This assessment has already ended.")
    OWNER = "owner", _("You run this assessment, so you can't join it.")
    UNAVAILABLE = "unavailable", _("This code is full or no longer active.")


class AssessmentPhase(models.TextChoices):
    UPCOMING = "upcoming", _("Upcoming")
    RUNNING = "running", _("Running")
    ENDED = "ended", _("Ended")
