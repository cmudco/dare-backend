import django.core.validators
from django.db import migrations, models

# OpenAI's documentation. Every other chat model that DARE's migrations add writes more
# than the 16,000 tokens that a chat with visuals and files asks for.
LIMITS = {"gpt-3.5-turbo": 4096}


def fill_known(apps, schema_editor):
    llms = apps.get_model("conversations", "LLM")._base_manager
    for identifier, limit in LIMITS.items():
        llms.filter(identifier=identifier).update(max_output_tokens=limit)


class Migration(migrations.Migration):

    dependencies = [
        ("conversations", "0133_drop_selected_dare_tools"),
    ]

    operations = [
        migrations.AddField(
            model_name="llm",
            name="max_output_tokens",
            field=models.PositiveIntegerField(
                blank=True,
                help_text="Longest reply the model can write, in tokens; empty when unknown. A provider refuses every message that asks for more, and with visuals and files on a chat asks for 16,000.",
                null=True,
                validators=[django.core.validators.MinValueValidator(1)],
            ),
        ),
        migrations.RunPython(fill_known, migrations.RunPython.noop),
    ]
