from collections import Counter

from django.db import migrations


def with_seats(snapshot):
    """A deliberation saved before seats were numbered, given seat and label.

    The numbering is a frozen copy of seat_labels in
    workflows/services/ensemble_workflow_builder.py, so later changes there
    cannot alter what this migration writes.
    """
    responders = snapshot["responders"]
    names = [responder["modelName"] for responder in responders]
    totals = Counter(names)
    seen = Counter()
    for seat, responder in enumerate(responders, start=1):
        name = responder["modelName"]
        if totals[name] == 1:
            label = name
        else:
            seen[name] += 1
            label = f"{name} · {seen[name]}"
        responder["seat"] = seat
        responder["label"] = label
    snapshot["chairman"]["seat"] = None
    snapshot["chairman"]["label"] = snapshot["chairman"]["modelName"]
    return snapshot


def backfill(apps, schema_editor):
    Message = apps.get_model("conversations", "Message")
    saved = Message._base_manager.filter(deliberation__isnull=False).exclude(
        deliberation__chairman__has_key="label"
    )
    for message in saved.only("id", "deliberation").iterator():
        Message._base_manager.filter(pk=message.pk).update(
            deliberation=with_seats(message.deliberation)
        )


class Migration(migrations.Migration):

    dependencies = [
        ("conversations", "0120_conversation_assessment"),
    ]

    operations = [
        migrations.RunPython(backfill, migrations.RunPython.noop),
    ]
