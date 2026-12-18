from django.conf import settings
from django.db import models
from django.db.models import F, Q
from django.utils.translation import gettext_lazy as _

from assessments.constants import (
    ASSESSMENT_TITLE_MAX_LENGTH,
    MASTER_PROMPT_MAX_LENGTH,
    STUDENT_NOTE_MAX_LENGTH,
)
from common.models import BaseModel, TimeStampMixin


class Assessment(BaseModel):
    """A timed assessment run on an access code group.

    ``is_active`` is the assessment-mode switch: an inactive row keeps its
    settings but locks nobody. Everyone in the group takes part, along with
    anyone enrolled from another group.
    """

    group = models.OneToOneField(
        "users.AccessCodeGroup",
        on_delete=models.CASCADE,
        related_name="assessment",
        help_text=_("Access code group whose code students use to take part."),
    )
    title = models.CharField(
        max_length=ASSESSMENT_TITLE_MAX_LENGTH,
        help_text=_("Name shown to students, such as the course and exam."),
    )
    starts_at = models.DateTimeField(
        help_text=_("When students' accounts lock to the assessment.")
    )
    ends_at = models.DateTimeField(
        help_text=_("When the lock lifts and assessment chats close.")
    )
    master_prompt = models.TextField(
        max_length=MASTER_PROMPT_MAX_LENGTH,
        blank=True,
        default="",
        help_text=_(
            "System prompt the server puts first in every assessment chat. "
            "Students never see it and cannot replace it."
        ),
    )
    saved_prompt = models.ForeignKey(
        "prompts.Prompt",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="assessments",
        help_text=_(
            "Saved prompt the master prompt was copied from, when the "
            "instructor picked one instead of writing it."
        ),
    )
    student_note = models.TextField(
        max_length=STUDENT_NOTE_MAX_LENGTH,
        blank=True,
        default="",
        help_text=_("Instructions shown to students in the rules panel."),
    )
    allowed_features = models.JSONField(
        default=list,
        blank=True,
        help_text=_("AssessmentFeature values students may use besides plain chat."),
    )

    objects = models.Manager()

    class Meta:
        constraints = [
            models.CheckConstraint(
                name="assessment_ends_after_start",
                condition=Q(ends_at__gt=F("starts_at")),
                violation_error_message=_("The end must be after the start."),
            ),
        ]
        indexes = [models.Index(fields=["starts_at", "ends_at"])]

    def __str__(self):
        return f"{self.title} ({self.group.access_code})"


class AssessmentEnrollment(TimeStampMixin):
    """A student who joined an assessment from outside its group."""

    assessment = models.ForeignKey(
        Assessment,
        on_delete=models.CASCADE,
        related_name="enrollments",
        help_text=_("Assessment the student joined."),
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="assessment_enrollments",
        help_text=_("Student who entered the assessment's code."),
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["assessment", "user"], name="unique_assessment_enrollment"
            ),
        ]

    def __str__(self):
        return f"{self.user} in {self.assessment}"
