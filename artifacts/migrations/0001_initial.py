import django.db.models.deletion
import django.db.models.manager
from django.db import migrations, models

MODELS = ("artifact", "artifactgroup")


def _relabel_content_types(apps, schema_editor, old, new):
    """Move the content type rows themselves: permissions, groups and log entries
    point at their ids."""
    ContentType = apps.get_model("contenttypes", "ContentType")
    rows = ContentType.objects.using(schema_editor.connection.alias)
    moving = rows.filter(app_label=old, model__in=MODELS)
    # `migrate` run by code from before this migration makes the rows anew.
    rows.filter(app_label=new, model__in=moving.values("model")).delete()
    moving.update(app_label=new)


def to_artifacts(apps, schema_editor):
    _relabel_content_types(apps, schema_editor, "conversations", "artifacts")


def to_conversations(apps, schema_editor):
    _relabel_content_types(apps, schema_editor, "artifacts", "conversations")


class Migration(migrations.Migration):
    """Takes over the artifact models from the conversations app. Their tables exist
    already, made by its migrations, and are not touched."""

    initial = True

    dependencies = [
        ("contenttypes", "0002_remove_content_type_name"),
        ("conversations", "0130_move_artifacts_to_their_own_app"),
        ("workflows", "0078_close_stuck_runs"),
    ]

    operations = [
        migrations.SeparateDatabaseAndState(
            state_operations=[
                migrations.CreateModel(
                    name="Artifact",
                    fields=[
                        (
                            "id",
                            models.BigAutoField(
                                auto_created=True,
                                primary_key=True,
                                serialize=False,
                                verbose_name="ID",
                            ),
                        ),
                        ("created_at", models.DateTimeField(auto_now_add=True)),
                        ("updated_at", models.DateTimeField(auto_now=True)),
                        ("is_active", models.BooleanField(default=True)),
                        ("is_deleted", models.BooleanField(default=False)),
                        (
                            "artifact_type",
                            models.CharField(
                                choices=[
                                    ("document", "Document"),
                                    ("code", "Code"),
                                    ("diagram", "Diagram"),
                                    ("chart", "Chart"),
                                    ("react", "React Component"),
                                    ("docx", "Word Document"),
                                    ("pptx", "PowerPoint Presentation"),
                                    ("pdf", "PDF Document"),
                                    ("html", "HTML Page"),
                                    ("svg", "SVG Image"),
                                ],
                                default="document",
                                help_text="Type of artifact (document, code, diagram).",
                                max_length=20,
                            ),
                        ),
                        (
                            "title",
                            models.CharField(
                                help_text="Title of the artifact.", max_length=500
                            ),
                        ),
                        (
                            "language",
                            models.CharField(
                                blank=True,
                                help_text="Programming language for code artifacts.",
                                max_length=50,
                                null=True,
                            ),
                        ),
                        (
                            "outline",
                            models.TextField(
                                blank=True,
                                default="",
                                help_text="Structured outline of the artifact sections.",
                            ),
                        ),
                        (
                            "content",
                            models.TextField(
                                blank=True,
                                default="",
                                help_text="Generated content of the artifact.",
                            ),
                        ),
                        (
                            "estimated_sections",
                            models.PositiveIntegerField(
                                default=10,
                                help_text="Estimated number of sections in the artifact.",
                            ),
                        ),
                        (
                            "current_section",
                            models.PositiveIntegerField(
                                default=0,
                                help_text="Current section being generated (0 = not started).",
                            ),
                        ),
                        (
                            "status",
                            models.CharField(
                                choices=[
                                    ("planning", "Planning"),
                                    ("generating", "Generating"),
                                    ("paused", "Paused"),
                                    ("completed", "Completed"),
                                    ("error", "Error"),
                                ],
                                default="planning",
                                help_text="Current status of artifact generation.",
                                max_length=20,
                            ),
                        ),
                        (
                            "metadata",
                            models.JSONField(
                                blank=True,
                                default=dict,
                                help_text="Additional metadata (LLM used, token counts, etc.).",
                            ),
                        ),
                        (
                            "filename",
                            models.CharField(
                                blank=True,
                                default="",
                                help_text="Filename with extension (e.g., 'chart.json', 'diagram.mmd') - determines renderer.",
                                max_length=255,
                            ),
                        ),
                        (
                            "content_type",
                            models.CharField(
                                blank=True,
                                default="",
                                help_text="MIME-like content type (e.g., 'application/vnd.dare.chart+json', 'text/mermaid').",
                                max_length=100,
                            ),
                        ),
                        (
                            "source_tool",
                            models.CharField(
                                blank=True,
                                default="",
                                help_text="DARE tool that created this artifact (e.g., 'create_chart', 'create_diagram').",
                                max_length=50,
                            ),
                        ),
                        (
                            "version",
                            models.PositiveIntegerField(
                                default=1,
                                help_text="Version number, incremented on each modification.",
                            ),
                        ),
                        (
                            "conversation",
                            models.ForeignKey(
                                blank=True,
                                help_text="The conversation this artifact belongs to.",
                                null=True,
                                on_delete=django.db.models.deletion.CASCADE,
                                related_name="artifacts",
                                to="conversations.conversation",
                            ),
                        ),
                        (
                            "message",
                            models.ForeignKey(
                                blank=True,
                                help_text="The AI message associated with this artifact.",
                                null=True,
                                on_delete=django.db.models.deletion.SET_NULL,
                                related_name="artifacts",
                                to="conversations.message",
                            ),
                        ),
                        (
                            "parent_artifact",
                            models.ForeignKey(
                                blank=True,
                                help_text="The previous version this artifact was derived from.",
                                null=True,
                                on_delete=django.db.models.deletion.SET_NULL,
                                related_name="child_versions",
                                to="artifacts.artifact",
                            ),
                        ),
                        (
                            "workflow_run_step",
                            models.ForeignKey(
                                blank=True,
                                help_text="The workflow run step this artifact belongs to.",
                                null=True,
                                on_delete=django.db.models.deletion.CASCADE,
                                related_name="artifacts",
                                to="workflows.workflowrunstep",
                            ),
                        ),
                    ],
                    options={
                        "verbose_name": "Artifact",
                        "verbose_name_plural": "Artifacts",
                        "db_table": "conversations_artifact",
                        "ordering": ["-created_at"],
                    },
                    managers=[
                        ("active_objects", django.db.models.manager.Manager()),
                    ],
                ),
                migrations.CreateModel(
                    name="ArtifactGroup",
                    fields=[
                        (
                            "id",
                            models.BigAutoField(
                                auto_created=True,
                                primary_key=True,
                                serialize=False,
                                verbose_name="ID",
                            ),
                        ),
                        ("created_at", models.DateTimeField(auto_now_add=True)),
                        ("updated_at", models.DateTimeField(auto_now=True)),
                        ("is_active", models.BooleanField(default=True)),
                        ("is_deleted", models.BooleanField(default=False)),
                        (
                            "base_title",
                            models.CharField(
                                help_text="Original title of the artifact (from first version).",
                                max_length=500,
                            ),
                        ),
                        (
                            "conversation",
                            models.ForeignKey(
                                blank=True,
                                help_text="The conversation this artifact group belongs to.",
                                null=True,
                                on_delete=django.db.models.deletion.CASCADE,
                                related_name="artifact_groups",
                                to="conversations.conversation",
                            ),
                        ),
                        (
                            "latest_version",
                            models.OneToOneField(
                                blank=True,
                                help_text="The most recent version of this artifact.",
                                null=True,
                                on_delete=django.db.models.deletion.SET_NULL,
                                related_name="is_latest_for",
                                to="artifacts.artifact",
                            ),
                        ),
                        (
                            "workflow_run_step",
                            models.ForeignKey(
                                blank=True,
                                help_text="The workflow run step this artifact group belongs to.",
                                null=True,
                                on_delete=django.db.models.deletion.CASCADE,
                                related_name="artifact_groups",
                                to="workflows.workflowrunstep",
                            ),
                        ),
                    ],
                    options={
                        "verbose_name": "Artifact Group",
                        "verbose_name_plural": "Artifact Groups",
                        "db_table": "conversations_artifactgroup",
                        "ordering": ["-created_at"],
                    },
                    managers=[
                        ("active_objects", django.db.models.manager.Manager()),
                    ],
                ),
                migrations.AddField(
                    model_name="artifact",
                    name="artifact_group",
                    field=models.ForeignKey(
                        blank=True,
                        help_text="The group containing all versions of this artifact.",
                        null=True,
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="versions",
                        to="artifacts.artifactgroup",
                    ),
                ),
                migrations.AddIndex(
                    model_name="artifact",
                    index=models.Index(
                        fields=["conversation", "status"],
                        name="artifact_conv_status_idx",
                    ),
                ),
            ],
        ),
        migrations.RunPython(to_artifacts, to_conversations),
    ]
