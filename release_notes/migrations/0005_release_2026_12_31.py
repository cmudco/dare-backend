"""
Release note: December 2026 (Ask DARE, visuals, AI modes, file answers, security).

Release migrations publish at the moment `migrate` runs, so each environment
announces them when its code lands there. RELEASES is in dialog order: the
first entry is shown first. Re-running is safe: each release is matched by
(source, version) and its items are replaced.
"""

from datetime import timedelta

from django.db import migrations
from django.utils import timezone

SOURCE = "DARE"

RELEASES = [
    {
        "version": "2026.12.31",
        "title": "Ask DARE, visuals and better file answers",
        "summary": "Our biggest update yet, with new Claude, GPT and Gemini models too.",
        "items": [
            {
                "kind": "new",
                "title": "Ask DARE knows your work",
                "body": "Ask about your own files, chats and spending. It prepares changes for you to approve, and tells you when something is ready or needs you.",
                "link_path": "/help/user-guide/find-your-way-around",
            },
            {
                "kind": "new",
                "title": "Visuals, pages, slides and documents",
                "body": "Open **Make** in a chat to get a drawing in the reply, a page beside it, PowerPoint slides or a Word document.",
                "link_path": "/conversation",
            },
            {
                "kind": "new",
                "title": "Decide how much the AI does",
                "body": "**Manual** stops after each step, **Augmented** asks before it uses a connected service, and **Automated** carries on by itself. Switch any time with the icon next to the model.",
                "link_path": "/settings/chat",
            },
            {
                "kind": "improved",
                "title": "Better answers from your files",
                "body": "A clearer file picker, follow-up questions that find the right passage, and answers that stay right as the chat goes on. Long chats cost less too.",
            },
            {
                "kind": "improved",
                "title": "Safer accounts and files",
                "body": "After several security reviews, sign-in, sharing and file access are better protected. Signing out now ends your session in every tab.",
            },
        ],
    },
]


def publish(apps, schema_editor):
    ReleaseNote = apps.get_model("release_notes", "ReleaseNote")
    ReleaseNoteItem = apps.get_model("release_notes", "ReleaseNoteItem")
    now = timezone.now()
    # Newest is shown first, so earlier entries get the later timestamps.
    for index, release in enumerate(RELEASES):
        note, _ = ReleaseNote.objects.update_or_create(
            source=SOURCE,
            version=release["version"],
            is_deleted=False,
            defaults={
                "title": release["title"],
                "summary": release.get("summary", ""),
                "published_at": now - timedelta(seconds=index),
            },
        )
        note.items.all().delete()
        ReleaseNoteItem.objects.bulk_create(
            ReleaseNoteItem(release_note=note, position=position, **item)
            for position, item in enumerate(release["items"], start=1)
        )


def unpublish(apps, schema_editor):
    ReleaseNote = apps.get_model("release_notes", "ReleaseNote")
    ReleaseNote.objects.filter(
        source=SOURCE, version__in=[release["version"] for release in RELEASES]
    ).delete()


class Migration(migrations.Migration):
    dependencies = [("release_notes", "0004_release_2026_12_04")]

    operations = [migrations.RunPython(publish, unpublish)]
