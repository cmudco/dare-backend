from django.db import migrations


class Migration(migrations.Migration):
    """`Artifact` and `ArtifactGroup` leave for the artifacts app, whose first
    migration takes them over; their tables stay as they are. `ArtifactCheckpoint`
    goes for good: nothing writes or reads it."""

    dependencies = [
        ("conversations", "0129_feedback_reply"),
    ]

    operations = [
        migrations.DeleteModel(name="ArtifactCheckpoint"),
        migrations.SeparateDatabaseAndState(
            state_operations=[
                migrations.RemoveField(
                    model_name="artifactgroup", name="latest_version"
                ),
                migrations.DeleteModel(name="Artifact"),
                migrations.DeleteModel(name="ArtifactGroup"),
            ],
        ),
    ]
