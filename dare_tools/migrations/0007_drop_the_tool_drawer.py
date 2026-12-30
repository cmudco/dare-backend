from django.db import migrations, models


def unlist_again(apps, schema_editor):
    """The column comes back with every tool listed."""
    tools = apps.get_model("dare_tools", "DareTool")._base_manager
    tools.filter(slug__in=("search_sessions", "use_skill", "make", "change")).update(
        is_listed=False
    )


class Migration(migrations.Migration):
    """Drops what only the tool drawer read. Going back, every tool gets the default
    category and no icon."""

    dependencies = [
        ("dare_tools", "0006_three_tools_to_make_things"),
    ]

    operations = [
        migrations.RunPython(migrations.RunPython.noop, unlist_again),
        migrations.AlterModelOptions(
            name="daretool",
            options={
                "ordering": ["name"],
                "verbose_name": "DARE Tool",
                "verbose_name_plural": "DARE Tools",
            },
        ),
        migrations.RemoveField(model_name="daretool", name="category"),
        migrations.RemoveField(model_name="daretool", name="icon"),
        migrations.RemoveField(model_name="daretool", name="is_listed"),
        migrations.AlterField(
            model_name="daretool",
            name="name",
            field=models.CharField(help_text="Name shown in the admin", max_length=100),
        ),
        migrations.AlterField(
            model_name="daretool",
            name="slug",
            field=models.SlugField(help_text="Identifier of this tool", unique=True),
        ),
        migrations.AlterField(
            model_name="daretool",
            name="function_name",
            field=models.CharField(
                help_text="The name the model calls it by, as in the registry",
                max_length=100,
            ),
        ),
    ]
