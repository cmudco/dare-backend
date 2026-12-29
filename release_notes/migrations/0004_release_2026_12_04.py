"""
Release notes: Nov 18 - Dec 4, 2026 (chat file drop, project sharing, assessments, graphs).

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
        "version": "2026.12.04-files",
        "title": "Drop in any file, share any project",
        "summary": "Files work the moment you drop them, and projects can be passed around.",
        "items": [
            {
                "kind": "new",
                "title": "Drop any file into a chat",
                "body": "Drag a PDF, Word file or spreadsheet into a conversation and it is read in full right away. You can index it for search later from **Sources**.",
                "link_path": "/conversation",
            },
            {
                "kind": "new",
                "title": "Share a project",
                "body": "Use **Share** in a project's menu to send it to people, a group or everyone. They get their own copy with your instructions, files and settings; chats and memory stay private.",
            },
            {
                "kind": "new",
                "title": "Shared with me and Duplicate",
                "body": "Projects shared with you have their own tab with **Make a copy**, and **Duplicate** copies one of your own.",
                "link_path": "/projects",
            },
            {
                "kind": "improved",
                "title": "Download files the sandbox makes",
                "body": "When the code sandbox saves a CSV, Excel, Markdown or PDF file, the reply shows a chip you can download.",
            },
            {
                "kind": "improved",
                "title": "Every file in the source picker",
                "body": "The chat source picker lists all your files with their status, so you can see what is still processing.",
            },
        ],
    },
    {
        "version": "2026.12.04-assessments",
        "title": "Run timed assessments in DARE",
        "summary": "Instructors can lock a group into a focused, timed session.",
        "items": [
            {
                "kind": "new",
                "title": "Assessment mode",
                "body": "In **My Groups**, open a group's **Assessment** tab to set a time window, a prompt and what students may use. Afterwards, review each student's chats or export them as CSV.",
                "link_path": "/groups",
            },
            {
                "kind": "new",
                "title": "A clear view for students",
                "body": "Students join with a code from the account menu. During the window they see a countdown, the rules, and only the tools you allowed; everything unlocks when it ends.",
            },
            {
                "kind": "new",
                "title": "Upcoming assessments",
                "body": "A notice in the header lists every assessment coming up, so no one is caught off guard.",
            },
            {
                "kind": "improved",
                "title": "My Groups",
                "body": "Group Wallet is now **My Groups**, with the wallet and assessments side by side for each group you own.",
            },
        ],
    },
    {
        "version": "2026.12.04-graphs",
        "title": "Knowledge graphs that explain themselves",
        "summary": "Clearer answers from graphs, and better name matching.",
        "items": [
            {
                "kind": "improved",
                "title": "Graph answers in plain sentences",
                "body": "A reply now lists the relationships it followed, such as who testified for whom, with their sources and which ones it cited. The route map is one click away.",
            },
            {
                "kind": "new",
                "title": "Re-check names",
                "body": "DARE scores how likely two names are the same person. Use **Re-check names** on a graph to tidy up matches after you add documents.",
                "link_path": "/knowledge-graphs",
            },
            {
                "kind": "improved",
                "title": "Chats remember their graph",
                "body": "The graph you pick stays with the chat, and answers use only that graph's relationships.",
            },
        ],
    },
    {
        "version": "2026.12.04-chat",
        "title": "See more of what the model is doing",
        "summary": "A context meter, more visible thinking, a user manual and many fixes.",
        "items": [
            {
                "kind": "new",
                "title": "Context window meter",
                "body": "A meter under the chat box shows how much of the model's memory your files and messages use, and warns you before it overflows.",
            },
            {
                "kind": "improved",
                "title": "Thinking from more models",
                "body": "GPT and Gemini models now show their reasoning in the thinking panel. A new effort slider goes up to each model's highest level, and **Gemini 4 Neon** joins the model picker.",
            },
            {
                "kind": "new",
                "title": "Built-in user manual",
                "body": "Step-by-step guides for every part of DARE, one click away under **Help**.",
                "link_path": "/help/user-guide",
            },
            {
                "kind": "improved",
                "title": "Sign in your way",
                "body": "Log in with your organization's single sign-on where it is set up, or request access and join with an invite code.",
            },
            {
                "kind": "fixed",
                "title": "Smaller fixes",
                "body": "Replies keep going after a dropped connection, **Stop** stays visible while you type, transcripts show once, and your role shows in **Settings**.",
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
    dependencies = [("release_notes", "0003_release_2026_11_17")]

    operations = [migrations.RunPython(publish, unpublish)]
