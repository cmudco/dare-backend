import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [("artifacts", "0002_rows_for_the_leaner_artifact")]

    operations = [
        migrations.RemoveIndex(model_name="artifact", name="artifact_conv_status_idx"),
        migrations.RemoveField(model_name="artifact", name="status"),
        migrations.RemoveField(model_name="artifact", name="outline"),
        migrations.RemoveField(model_name="artifact", name="estimated_sections"),
        migrations.RemoveField(model_name="artifact", name="current_section"),
        migrations.RemoveField(model_name="artifact", name="parent_artifact"),
        migrations.RemoveField(model_name="artifact", name="filename"),
        migrations.RemoveField(model_name="artifact", name="content_type"),
        migrations.RenameField(
            model_name="artifact", old_name="artifact_type", new_name="kind"
        ),
        migrations.RenameField(
            model_name="artifact", old_name="artifact_group", new_name="group"
        ),
        migrations.AddField(
            model_name="artifact",
            name="position",
            field=models.PositiveIntegerField(
                blank=True,
                help_text="How many characters of the reply came before it, if known.",
                null=True,
            ),
        ),
        migrations.AlterField(
            model_name="artifact",
            name="kind",
            field=models.CharField(
                choices=[
                    ("visual", "Visual"),
                    ("page", "Page"),
                    ("slides", "Slides"),
                    ("document", "Document"),
                    ("markdown", "Markdown Document"),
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
                help_text="What it is: decides how it is shown and downloaded.",
                max_length=20,
            ),
        ),
        migrations.AlterField(
            model_name="artifact",
            name="group",
            field=models.ForeignKey(
                help_text="The group containing all versions of this artifact.",
                on_delete=django.db.models.deletion.CASCADE,
                related_name="versions",
                to="artifacts.artifactgroup",
            ),
        ),
        migrations.AlterField(
            model_name="artifact",
            name="message",
            field=models.ForeignKey(
                blank=True,
                help_text="The reply this version was made in.",
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name="artifacts",
                to="conversations.message",
            ),
        ),
        migrations.AlterField(
            model_name="artifact",
            name="content",
            field=models.TextField(
                blank=True, default="", help_text="The source it is shown from."
            ),
        ),
        migrations.AlterField(
            model_name="artifact",
            name="language",
            field=models.CharField(
                blank=True,
                help_text="Language of the code block it was opened from.",
                max_length=50,
                null=True,
            ),
        ),
        migrations.AlterField(
            model_name="artifact",
            name="source_tool",
            field=models.CharField(
                blank=True,
                default="",
                help_text="Tool that made this version, empty for an edit by hand.",
                max_length=50,
            ),
        ),
        migrations.AlterField(
            model_name="artifact",
            name="metadata",
            field=models.JSONField(
                blank=True,
                default=dict,
                help_text="What the tool that made it keeps to recognize it.",
            ),
        ),
        migrations.AddConstraint(
            model_name="artifact",
            constraint=models.UniqueConstraint(
                condition=models.Q(is_active=True, is_deleted=False),
                fields=("group", "version"),
                name="unique_artifact_version",
            ),
        ),
    ]
