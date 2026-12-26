from django.db import models

from artifacts.constants import ArtifactStatus, ArtifactType
from common.managers import ActiveObjectsManager
from common.models import BaseModel
from conversations.models import Conversation, Message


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
    """
    Model for long-form generated content (documents, code, diagrams).
    Supports section-by-section generation with pause/resume capability.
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
        help_text="The AI message associated with this artifact.",
    )
    artifact_group = models.ForeignKey(
        "ArtifactGroup",
        on_delete=models.CASCADE,
        related_name="versions",
        null=True,
        blank=True,
        help_text="The group containing all versions of this artifact.",
    )
    parent_artifact = models.ForeignKey(
        "self",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="child_versions",
        help_text="The previous version this artifact was derived from.",
    )

    artifact_type = models.CharField(
        max_length=20,
        choices=ArtifactType.choices,
        default=ArtifactType.DOCUMENT,
        help_text="Type of artifact (document, code, diagram).",
    )
    title = models.CharField(max_length=500, help_text="Title of the artifact.")
    language = models.CharField(
        max_length=50,
        blank=True,
        null=True,
        help_text="Programming language for code artifacts.",
    )
    outline = models.TextField(
        blank=True, default="", help_text="Structured outline of the artifact sections."
    )
    content = models.TextField(
        blank=True, default="", help_text="Generated content of the artifact."
    )

    estimated_sections = models.PositiveIntegerField(
        default=10, help_text="Estimated number of sections in the artifact."
    )
    current_section = models.PositiveIntegerField(
        default=0, help_text="Current section being generated (0 = not started)."
    )

    status = models.CharField(
        max_length=20,
        choices=ArtifactStatus.choices,
        default=ArtifactStatus.PLANNING,
        help_text="Current status of artifact generation.",
    )

    metadata = models.JSONField(
        default=dict,
        blank=True,
        help_text="Additional metadata (LLM used, token counts, etc.).",
    )

    # Unified artifact system fields
    filename = models.CharField(
        max_length=255,
        blank=True,
        default="",
        help_text="Filename with extension (e.g., 'chart.json', 'diagram.mmd') - determines renderer.",
    )
    content_type = models.CharField(
        max_length=100,
        blank=True,
        default="",
        help_text="MIME-like content type (e.g., 'application/vnd.dare.chart+json', 'text/mermaid').",
    )
    source_tool = models.CharField(
        max_length=50,
        blank=True,
        default="",
        help_text="DARE tool that created this artifact (e.g., 'create_chart', 'create_diagram').",
    )

    # Version tracking for modifications
    version = models.PositiveIntegerField(
        default=1, help_text="Version number, incremented on each modification."
    )

    active_objects = ActiveObjectsManager()

    class Meta:
        # The table was made in the conversations app and keeps its name.
        db_table = "conversations_artifact"
        ordering = ["-created_at"]
        verbose_name = "Artifact"
        verbose_name_plural = "Artifacts"
        indexes = [
            models.Index(
                fields=["conversation", "status"], name="artifact_conv_status_idx"
            ),
        ]

    def __str__(self):
        return f"{self.title} ({self.get_status_display()})"

    @property
    def owner(self):
        """The user who owns this artifact, whichever host it lives on."""
        if self.conversation_id:
            return self.conversation.user
        if self.workflow_run_step_id:
            return self.workflow_run_step.workflow_run.workflow.user
        return None

    @property
    def progress(self) -> float:
        """Calculate generation progress as a percentage."""
        if self.estimated_sections == 0:
            return 0.0
        return min(1.0, self.current_section / self.estimated_sections)

    @property
    def sections_remaining(self) -> int:
        """Calculate remaining sections to generate."""
        return max(0, self.estimated_sections - self.current_section)

    @property
    def word_count(self) -> int:
        """Calculate word count of generated content."""
        return len(self.content.split()) if self.content else 0

    def create_new_version(self) -> "Artifact":
        """
        Create a new version based on this artifact.
        Copies current content and increments version number.
        The new artifact is linked as a child of this one.

        Returns:
            Artifact: The newly created version
        """
        new_artifact = Artifact(
            conversation=self.conversation,
            workflow_run_step=self.workflow_run_step,
            artifact_group=self.artifact_group,
            parent_artifact=self,
            artifact_type=self.artifact_type,
            title=self.title,
            language=self.language,
            outline=self.outline,
            content=self.content,
            filename=self.filename,
            content_type=self.content_type,
            source_tool=self.source_tool,
            metadata=self.metadata,
            estimated_sections=self.estimated_sections,
            current_section=self.current_section,
            status=ArtifactStatus.PLANNING,
            version=self.version + 1,
        )
        new_artifact.save()

        # Update group's latest_version
        if self.artifact_group:
            self.artifact_group.latest_version = new_artifact
            self.artifact_group.save(update_fields=["latest_version", "updated_at"])

        return new_artifact
