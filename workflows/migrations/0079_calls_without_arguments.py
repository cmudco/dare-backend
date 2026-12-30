from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("workflows", "0078_close_stuck_runs"),
        # So that undoing the release there undoes this too.
        ("conversations", "0135_calls_without_arguments"),
    ]

    operations = [
        migrations.AlterField(
            model_name="workflowsteptoolcall",
            name="arguments",
            field=models.JSONField(
                default=dict,
                help_text="Arguments passed to the tool. Null when the call broke off, "
                "so that nobody could read them.",
                null=True,
            ),
        ),
    ]
