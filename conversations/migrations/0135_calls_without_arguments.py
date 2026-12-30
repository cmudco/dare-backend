from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [("conversations", "0134_llm_max_output_tokens")]

    operations = [
        migrations.AlterField(
            model_name="messagetoolcall",
            name="arguments",
            field=models.JSONField(
                default=dict,
                help_text="Arguments passed to the tool. Null when the call broke off, "
                "so that nobody could read them.",
                null=True,
            ),
        ),
    ]
