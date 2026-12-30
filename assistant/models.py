from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.db.models import Q
from django.utils.translation import gettext_lazy as _

from assistant.constants import (
    PAGE_PATH_MAX_LENGTH,
    SUGGESTION_SUBJECT_MAX_LENGTH,
    SUMMARY_MAX_LENGTH,
    AssistantMessageStatus,
    AssistantRole,
    ProposalStatus,
    SuggestionAnswer,
    SuggestionKind,
)
from common.managers import ActiveObjectsManager
from common.models import BaseModel


class AssistantKnowledgeSource(BaseModel):
    """A file the platform assistant answers platform questions from.

    The file is ingested through the normal pipeline under its owner (a staff
    account); the assistant searches it on every user's behalf without ever
    granting them access to the file itself.
    """

    file = models.OneToOneField(
        "files.File",
        on_delete=models.CASCADE,
        related_name="assistant_knowledge_source",
        help_text=_("Ingested file that holds platform documentation."),
    )
    label = models.CharField(
        max_length=255,
        blank=True,
        default="",
        help_text=_("Admin-facing description, e.g. 'Platform user guide v3'."),
    )

    objects = models.Manager()
    active_objects = ActiveObjectsManager()

    class Meta:
        verbose_name = _("assistant knowledge source")
        verbose_name_plural = _("assistant knowledge sources")

    def __str__(self):
        return self.label or self.file.name

    def clean(self):
        # Vector search is scoped to one owner's index, so every active source
        # must be ingested under the same account.
        other_owner = (
            AssistantKnowledgeSource.active_objects.exclude(pk=self.pk)
            .exclude(file__user_id=self.file.user_id)
            .exists()
        )
        if self.is_active and other_owner:
            raise ValidationError(
                _("All active knowledge files must be owned by the same account.")
            )


class AssistantThread(BaseModel):
    """One conversation with the assistant: Today, where all news arrives, the
    channel of a project, or a chat the user started."""

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="assistant_threads",
        help_text=_("User the thread belongs to."),
    )
    is_today = models.BooleanField(
        default=False, help_text=_("The user's main thread; there is one.")
    )
    project = models.ForeignKey(
        "projects.PersonalProject",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="assistant_threads",
        help_text=_("The project this thread is the channel of."),
    )

    objects = models.Manager()
    active_objects = ActiveObjectsManager()

    class Meta:
        verbose_name = _("assistant thread")
        verbose_name_plural = _("assistant threads")
        ordering = ["-created_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["user"],
                condition=Q(is_today=True),
                name="unique_today_assistant_thread",
            ),
            models.UniqueConstraint(
                fields=["user", "project"], name="unique_project_assistant_thread"
            ),
        ]

    def __str__(self):
        return f"Assistant thread {self.pk} ({self.user_id})"


class AssistantMessage(BaseModel):
    """A user question or an assistant answer in a thread."""

    thread = models.ForeignKey(
        AssistantThread,
        on_delete=models.CASCADE,
        related_name="messages",
        help_text=_("Thread the message belongs to."),
    )
    role = models.CharField(
        max_length=16,
        choices=AssistantRole.choices,
        help_text=_("Who wrote the message."),
    )
    content = models.TextField(blank=True, default="", help_text=_("Message text."))
    notification = models.ForeignKey(
        "notifications.Notification",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="assistant_messages",
        help_text=_("The news a question is about, when the user asked about one."),
    )
    status = models.CharField(
        max_length=16,
        choices=AssistantMessageStatus.choices,
        default=AssistantMessageStatus.COMPLETED,
        help_text=_("Lifecycle of an assistant answer; user messages are completed."),
    )
    page_path = models.CharField(
        max_length=PAGE_PATH_MAX_LENGTH,
        blank=True,
        default="",
        help_text=_("Route the user was on when asking."),
    )
    llm = models.ForeignKey(
        "conversations.LLM",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="assistant_messages",
        help_text=_("Model that wrote the answer."),
    )
    tool_calls = models.JSONField(
        default=list,
        blank=True,
        help_text=_("Tools the answer used: name, arguments, status, round."),
    )
    input_tokens = models.PositiveIntegerField(
        default=0, help_text=_("Prompt tokens summed across tool rounds.")
    )
    output_tokens = models.PositiveIntegerField(
        default=0, help_text=_("Completion tokens summed across tool rounds.")
    )

    objects = models.Manager()
    active_objects = ActiveObjectsManager()

    class Meta:
        verbose_name = _("assistant message")
        verbose_name_plural = _("assistant messages")
        ordering = ["created_at", "id"]
        indexes = [models.Index(fields=["thread", "created_at"])]

    def __str__(self):
        return f"{self.role} message {self.pk} in thread {self.thread_id}"


class AssistantProposal(BaseModel):
    """Changes the assistant suggested; nothing changes until the user applies.

    ``plan["actions"]`` holds each proposed action with the names resolved at
    proposal time (for display), whether it is applied, and the journal of
    what applying it changed, which is exactly what undoing it reverts.
    """

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="assistant_proposals",
        help_text=_("User whose files, chats and projects the plan changes."),
    )
    message = models.ForeignKey(
        AssistantMessage,
        null=True,
        blank=True,
        on_delete=models.CASCADE,
        related_name="proposals",
        help_text=_("Assistant answer that presented the proposal."),
    )
    summary = models.CharField(
        max_length=SUMMARY_MAX_LENGTH, help_text=_("One-line description of the plan.")
    )
    plan = models.JSONField(
        help_text=_("{actions: [{id, type, name, files, conversations, status, ...}]}.")
    )
    status = models.CharField(
        max_length=24,
        choices=ProposalStatus.choices,
        default=ProposalStatus.PENDING,
        help_text=_("How much of the plan is applied, or that it was discarded."),
    )
    decided_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text=_("When the user last applied, undid or discarded part of it."),
    )

    objects = models.Manager()
    active_objects = ActiveObjectsManager()

    class Meta:
        verbose_name = _("assistant proposal")
        verbose_name_plural = _("assistant proposals")
        ordering = ["created_at"]

    def __str__(self):
        return f"Proposal {self.pk} ({self.status}) for {self.user_id}"


class AssistantSuggestionAnswer(BaseModel):
    """What the user did with a suggestion, so it is not raised again."""

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="assistant_suggestion_answers",
        help_text=_("User the suggestion was shown to."),
    )
    kind = models.CharField(
        max_length=32,
        choices=SuggestionKind.choices,
        help_text=_("What the suggestion was about."),
    )
    subject = models.CharField(
        max_length=SUGGESTION_SUBJECT_MAX_LENGTH,
        blank=True,
        default="",
        help_text=_("The exact occurrence; empty when the whole kind is turned off."),
    )
    answer = models.CharField(
        max_length=16,
        choices=SuggestionAnswer.choices,
        help_text=_("Accepted, dismissed, or this kind turned off."),
    )

    objects = models.Manager()
    active_objects = ActiveObjectsManager()

    class Meta:
        verbose_name = _("assistant suggestion answer")
        verbose_name_plural = _("assistant suggestion answers")
        constraints = [
            models.UniqueConstraint(
                fields=["user", "kind", "subject"],
                name="unique_assistant_suggestion_answer",
            )
        ]

    def __str__(self):
        return f"{self.kind} {self.answer} by {self.user_id}"
