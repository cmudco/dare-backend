from django.db import migrations


class Migration(migrations.Migration):
    """The switches of an agent decide which tools it has. Going back brings the
    relation without its rows: every agent then has no tool selected."""

    dependencies = [
        ("agents", "0006_artifacts_on_by_default"),
        # Reads the relation once more, to turn the switch on.
        ("dare_tools", "0006_three_tools_to_make_things"),
    ]

    operations = [
        migrations.RemoveField(model_name="agent", name="dare_tools"),
    ]
