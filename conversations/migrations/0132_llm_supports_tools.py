from django.db import migrations, models


def mark_llama(apps, schema_editor):
    """DARE's own Llama service passes no tools on."""
    llms = apps.get_model("conversations", "LLM")._base_manager
    llms.filter(provider="llama").update(supports_tools=False)


class Migration(migrations.Migration):

    dependencies = [
        ("conversations", "0131_skill_of_a_message"),
    ]

    operations = [
        migrations.AddField(
            model_name="llm",
            name="supports_tools",
            field=models.BooleanField(
                default=True,
                help_text="Whether this model can call tools. Without them a chat with it searches documents up front and makes no visuals, pages or files.",
            ),
        ),
        migrations.RunPython(mark_llama, migrations.RunPython.noop),
        migrations.AddConstraint(
            model_name="llm",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    ("provider", "llama"), ("supports_tools", True), _negated=True
                ),
                name="llama_without_tools",
                violation_error_message="DARE passes no tools on to Llama models. Untick “Supports tools”.",
            ),
        ),
    ]
