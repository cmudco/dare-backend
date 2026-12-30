from django.db import migrations


class Migration(migrations.Migration):
    """The switches of a chat decide which tools it has. Going back brings the
    relation without its rows: every chat then has no tool selected."""

    dependencies = [
        ("conversations", "0132_llm_supports_tools"),
        # Reads the relation once more, to turn the switch on.
        ("dare_tools", "0006_three_tools_to_make_things"),
    ]

    operations = [
        migrations.RemoveField(model_name="conversation", name="selected_dare_tools"),
    ]
