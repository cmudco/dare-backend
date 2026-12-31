from django.db import migrations, models


def take_the_reply_from_drafts(apps, schema_editor):
    """The code from before knows a draft by its missing reply. It would show one that
    still has it to everybody who may read the chat."""
    artifacts = apps.get_model("artifacts", "Artifact")._base_manager
    drafts = artifacts.using(schema_editor.connection.alias).filter(is_draft=True)
    drafts.update(message=None)


class Migration(migrations.Migration):
    """Drafts from before keep no reply (``message`` is null) and no flag: a code block
    that was opened from a chat looks the same, so nothing tells them apart."""

    dependencies = [("artifacts", "0003_leaner_artifact")]

    operations = [
        migrations.AddField(
            model_name="artifact",
            name="is_draft",
            field=models.BooleanField(
                default=False,
                help_text="Made by an answer of that reply which has since been written "
                "anew. Only the owner of the chat sees it.",
            ),
        ),
        migrations.RunPython(migrations.RunPython.noop, take_the_reply_from_drafts),
    ]
