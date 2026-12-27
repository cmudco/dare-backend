from django.db import migrations

# Rows of past calls point at them, so they are switched off and not deleted.
REPLACED = (
    "create_chart",
    "create_diagram",
    "create_docx",
    "create_pptx",
    "create_react_component",
    "update_artifact",
    "update_artifact_inline",
)
MAKING = {
    "use_skill": ("Use Skill", "Open a skill's instructions."),
    "make": ("Make", "Make a visual, a page, slides or a document."),
    "change": ("Change", "Change parts of something that was made."),
}


def keep_making(apps):
    """A chat or an agent could make things with one of the old tools selected; from
    now on only its switch decides."""
    for label, selected in (
        ("conversations.Conversation", "selected_dare_tools"),
        ("agents.Agent", "dare_tools"),
    ):
        apps.get_model(label)._base_manager.filter(
            **{f"{selected}__slug__in": REPLACED}, artifacts_enabled=False
        ).update(artifacts_enabled=True)


def add_three(apps, schema_editor):
    keep_making(apps)
    tools = apps.get_model("dare_tools", "DareTool")._base_manager
    tools.filter(slug__in=REPLACED).update(is_active=False)
    for slug, (name, description) in MAKING.items():
        tools.update_or_create(
            slug=slug,
            defaults={
                "name": name,
                "description": description,
                "category": "visualization",
                "function_name": slug,
                "is_active": True,
                "is_deleted": False,
                # The chat's switch and the picked skill decide about them.
                "is_listed": False,
            },
        )


def bring_seven_back(apps, schema_editor):
    """The switches stay on: which of them were off before is not known."""
    tools = apps.get_model("dare_tools", "DareTool")._base_manager
    tools.filter(slug__in=REPLACED).update(is_active=True)
    tools.filter(slug__in=MAKING).update(is_active=False)


class Migration(migrations.Migration):

    dependencies = [
        ("dare_tools", "0005_unlist_search_sessions"),
        ("conversations", "0131_skill_of_a_message"),
        ("agents", "0006_artifacts_on_by_default"),
    ]

    operations = [
        migrations.RunPython(add_three, bring_seven_back),
    ]
