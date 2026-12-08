"""Seed the group memory flag disabled by default."""

from django.db import migrations

KEY = "enable_group_memory"
DESCRIPTION = (
    "Group memory: a member proposes one of their memories to their group, "
    "the group's owner approves or declines it, and approved memories are "
    "shown to members and used in their chats."
)


def seed(apps, schema_editor):
    FeatureFlag = apps.get_model("feature_flags", "FeatureFlag")
    FeatureFlag.objects.update_or_create(
        key=KEY,
        defaults={"description": DESCRIPTION, "default_enabled": False},
    )


def unseed(apps, schema_editor):
    FeatureFlag = apps.get_model("feature_flags", "FeatureFlag")
    FeatureFlag.objects.filter(key=KEY).delete()


class Migration(migrations.Migration):
    dependencies = [
        ("feature_flags", "0009_seed_rag_ocr_flags"),
    ]

    operations = [
        migrations.RunPython(seed, reverse_code=unseed),
    ]
