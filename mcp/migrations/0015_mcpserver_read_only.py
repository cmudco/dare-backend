from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("mcp", "0014_mcpserver_runs_without_approval"),
    ]

    operations = [
        migrations.RenameField(
            model_name="mcpserver",
            old_name="runs_without_approval",
            new_name="read_only",
        ),
        migrations.AlterField(
            model_name="mcpserver",
            name="read_only",
            field=models.BooleanField(
                default=False,
                help_text="No tool on this server changes anything outside the chat, so a panel or council may use it. Leave off unless that is certain.",
            ),
        ),
    ]
