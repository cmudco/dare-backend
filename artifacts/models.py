from typing import Any

from django.db import models

from artifacts.constants import ArtifactKind
from common.managers import ActiveObjectsManager
from common.models import BaseModel
from conversations.models import Conversation, Message


class ArtifactManager(ActiveObjectsManager):
    """Leaves out rows of a kind that is not in ``ArtifactKind``: the table keeps them,
    but nothing can show them."""

    def get_queryset(self):
        return super().get_queryset().filter(kind__in=ArtifactKind.values)


class ArtifactGroup(BaseModel):
    """
    Groups all versions of an artifact together.
    Enables version history, diffing, and rollback capabilities.
    """

    conversation = models.ForeignKey(
        Conversation,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="artifact_groups",
        help_text="The conversation this artifact group belongs to.",
    )
    workflow_run_step = models.ForeignKey(
        "workflows.WorkflowRunStep",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="artifact_groups",
        help_text="The workflow run step this artifact group belongs to.",
    )
    base_title = models.CharField(
        max_length=500, help_text="Original title of the artifact (from first version)."
    )
    latest_version = models.OneToOneField(
        "Artifact",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="is_latest_for",
        help_text="The most recent version of this artifact.",
    )

    active_objects = ActiveObjectsManager()
    # Declaring a custom manager suppresses Django's implicit ``objects`` —
    # restore it (second, so active_objects stays the default manager).
    objects = models.Manager()

    class Meta:
        # The table was made in the conversations app and keeps its name.
        db_table = "conversations_artifactgroup"
        ordering = ["-created_at"]
        verbose_name = "Artifact Group"
        verbose_name_plural = "Artifact Groups"

    def __str__(self):
        return f"ArtifactGroup: {self.base_title}"


class Artifact(BaseModel):
    """One version of something made in a chat or a workflow run.

    It lives where its group does: ``create_artifact`` makes both in one place, and
    ``create_new_version`` stays there.
    """

    conversation = models.ForeignKey(
        Conversation,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="artifacts",
        help_text="The conversation this artifact belongs to.",
    )
    workflow_run_step = models.ForeignKey(
        "workflows.WorkflowRunStep",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="artifacts",
        help_text="The workflow run step this artifact belongs to.",
    )
    message = models.ForeignKey(
        Message,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="artifacts",
        help_text="The reply this version was made in.",
    )
    is_draft = models.BooleanField(
        default=False,
        help_text="Made by an answer of that reply which has since been written anew. "
        "Only the owner of the chat sees it.",
    )
    group = models.ForeignKey(
        ArtifactGroup,
        on_delete=models.CASCADE,
        related_name="versions",
        help_text="The group containing all versions of this artifact.",
    )
    version = models.PositiveIntegerField(
        default=1, help_text="Version number, incremented on each modification."
    )

    kind = models.CharField(
        max_length=20,
        choices=ArtifactKind.choices,
        help_text="What it is: decides how it is shown.",
    )
    title = models.CharField(max_length=500, help_text="Title of the artifact.")
    content = models.TextField(
        blank=True, default="", help_text="The source it is shown from."
    )
    language = models.CharField(
        max_length=50,
        blank=True,
        null=True,
        help_text="Language of the code block it was opened from.",
    )
    position = models.PositiveIntegerField(
        null=True,
        blank=True,
        help_text="How many characters of the reply came before it, if known.",
    )

    source_tool = models.CharField(
        max_length=50,
        blank=True,
        default="",
        help_text="Tool that made this version, empty for an edit by hand.",
    )
    metadata = models.JSONField(
        default=dict,
        blank=True,
        help_text="What the tool that made it keeps to recognize it.",
    )

    active_objects = ArtifactManager()

    # Not the tool: an edit by hand stands where the edited version stood, but no tool
    # made it.
    KEPT_BY_NEW_VERSIONS = (
        "conversation",
        "workflow_run_step",
        "message",
        "is_draft",
        "position",
        "group",
        "kind",
        "title",
        "content",
        "language",
        "metadata",
    )

    class Meta:
        # The table was made in the conversations app and keeps its name.
        db_table = "conversations_artifact"
        ordering = ["-created_at"]
        verbose_name = "Artifact"
        verbose_name_plural = "Artifacts"
        constraints = [
            models.UniqueConstraint(
                fields=["group", "version"],
                condition=models.Q(is_active=True, is_deleted=False),
                name="unique_artifact_version",
            ),
        ]

    def __str__(self):
        return f"{self.title} (v{self.version})"

    @property
    def owner(self):
        """The user who owns this artifact, whichever host it lives on."""
        if self.conversation_id:
            return self.conversation.user
        if self.workflow_run_step_id:
            return self.workflow_run_step.workflow_run.workflow.user
        return None

    @property
    def is_newest(self) -> bool:
        return self.group.latest_version_id == self.id

    @property
    def is_sent_whole(self) -> bool:
        """Whether lists and events carry the content.

        Never that of a PDF, which is large, and in a chat only that of the newest
        version. A workflow has no view for a single version, so it sends all.
        """
        is_older_in_chat = self.conversation_id is not None and not self.is_newest
        return self.kind != ArtifactKind.PDF and not is_older_in_chat

    def create_new_version(self, **changes: Any) -> "Artifact":
        """Save the group's next version: a copy of this one with ``changes``.

        To number versions safely, go through ``create_artifact_version``.
        """
        kept = {name: getattr(self, name) for name in self.KEPT_BY_NEW_VERSIONS}
        if "message" in changes:
            # An answer that stands made it, whatever became of the version before.
            kept["is_draft"] = False
        highest = self.group.versions.aggregate(models.Max("version"))["version__max"]
        artifact = Artifact.active_objects.create(
            **{**kept, **changes}, version=highest + 1
        )
        self.group.latest_version = artifact
        self.group.save(update_fields=["latest_version", "updated_at"])
        return artifact
