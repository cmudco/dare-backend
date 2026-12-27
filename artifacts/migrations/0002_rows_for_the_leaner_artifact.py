import re
from itertools import batched, count

from django.db import migrations
from django.db.models import Count, F, OuterRef, Subquery
from django.db.models.fields.json import KeyTextTransform

BATCH_SIZE = 500

# (before, after). "word" exists only on the way back: it keeps Word documents apart from
# the Markdown ones, which take their old name again.
RENAMED_KINDS = (("document", "markdown"), ("word", "document"))

# Old kind: the extension and the content type its tool gave it.
FILES = {
    "chart": ("json", "application/vnd.dare.chart+json"),
    "code": ("txt", "text/plain"),
    "diagram": ("mmd", "text/mermaid"),
    "document": ("md", "text/markdown"),
    "docx": ("docx", "application/vnd.dare.docx+json"),
    "html": ("html", "text/html"),
    "pdf": ("pdf", "application/pdf"),
    "pptx": ("pptx", "application/vnd.dare.pptx+json"),
    "react": ("jsx", "application/vnd.dare.react+jsx"),
    "svg": ("svg", "image/svg+xml"),
}
# The extension of a code block, where it is not the name of the language.
EXTENSIONS = {
    "bash": "sh",
    "csharp": "cs",
    "javascript": "js",
    "python": "py",
    "ruby": "rb",
    "rust": "rs",
    "shell": "sh",
    "text": "txt",
    "typescript": "ts",
}


def _rows(apps, schema_editor, model):
    # Deleted ones too.
    return apps.get_model(model)._base_manager.using(schema_editor.connection.alias)


def _rename_kinds(artifacts, pairs):
    for old, new in pairs:
        artifacts.filter(artifact_type=old).update(artifact_type=new)


def _move_to_the_chat_of_the_reply(artifacts, messages):
    """A version that was made in a reply lives in the chat of that reply."""
    chat = messages.filter(id=OuterRef("message")).values("conversation")[:1]
    artifacts.exclude(message=None).exclude(
        conversation=F("message__conversation")
    ).update(conversation=Subquery(chat))


def _give_each_a_group(artifacts, groups):
    """Artifacts from before there were groups: a version joins the one it was made from."""
    for artifact in artifacts.filter(artifact_group=None).order_by("id"):
        parent = artifact.parent_artifact
        artifact.artifact_group = (parent and parent.artifact_group) or groups.create(
            conversation=artifact.conversation,
            workflow_run_step=artifact.workflow_run_step,
            base_title=artifact.title,
        )
        artifact.save(update_fields=["artifact_group"])


def _give_each_chat_its_own_groups(artifacts, groups):
    """A version lives in the chat it was made in, and so does its group."""
    in_chats = artifacts.exclude(conversation=None)
    in_chats.exclude(workflow_run_step=None).update(workflow_run_step=None)
    strays = in_chats.exclude(conversation=F("artifact_group__conversation"))
    for home in strays.order_by().values("artifact_group", "conversation").distinct():
        versions = artifacts.filter(**home)
        group = groups.create(
            conversation_id=home["conversation"],
            base_title=versions.earliest("id").title,
        )
        versions.update(artifact_group=group)


def _number_the_versions(live):
    """Where a group has a number twice, count again in the order they were made."""
    counted = live.values("artifact_group").annotate(
        versions=Count("id"), numbers=Count("version", distinct=True)
    )
    for group in counted.filter(versions__gt=F("numbers")).values("artifact_group"):
        versions = list(live.filter(**group).only("version").order_by("id"))
        for artifact, number in zip(versions, count(versions[0].version)):
            artifact.version = number
        live.bulk_update(versions, ["version"])


def _point_at_the_newest(live, groups):
    newest = live.filter(artifact_group=OuterRef("id")).order_by("-version")
    # Emptied first: two groups may never point at the same version, not even midway.
    groups.update(latest_version=None)
    groups.update(latest_version=Subquery(newest.values("id")[:1]))


def forward(apps, schema_editor):
    artifacts = _rows(apps, schema_editor, "artifacts.Artifact")
    groups = _rows(apps, schema_editor, "artifacts.ArtifactGroup")
    messages = _rows(apps, schema_editor, "conversations.Message")
    live = artifacts.filter(is_active=True, is_deleted=False)

    _move_to_the_chat_of_the_reply(artifacts, messages)
    _rename_kinds(artifacts, RENAMED_KINDS)
    # Code blocks kept their language in the metadata.
    artifacts.filter(language=None, metadata__has_key="language").update(
        language=KeyTextTransform("language", "metadata")
    )
    _give_each_a_group(artifacts, groups)
    _give_each_chat_its_own_groups(artifacts, groups)
    _number_the_versions(live)
    _point_at_the_newest(live, groups)


def _file_name(artifact):
    kind, language = artifact.artifact_type, artifact.language
    extension, _content_type = FILES[kind]
    if kind == "code" and language:
        extension = EXTENSIONS.get(language, language)
    if kind == "react" and language in ("ts", "tsx", "typescript"):
        extension = "tsx"
    stem = re.sub(r"(?:[^\w-]|_)+", "_", artifact.title.lower()).strip("_")
    return f"{stem[:200] or 'artifact'}.{extension}"


def back(apps, schema_editor):
    """Fill what 0003 brings back empty, and only that."""
    artifacts = _rows(apps, schema_editor, "artifacts.Artifact")
    _rename_kinds(artifacts, [(new, old) for old, new in reversed(RENAMED_KINDS)])

    artifacts.filter(status="planning").update(status="completed")
    before = artifacts.filter(
        artifact_group=OuterRef("artifact_group"), version__lt=OuterRef("version")
    ).order_by("-version", "-id")
    artifacts.filter(parent_artifact=None, version__gt=1).update(
        parent_artifact=Subquery(before.values("id")[:1])
    )
    unnamed = artifacts.filter(filename="", artifact_type__in=FILES).only(
        "artifact_type", "language", "title"
    )
    for batch in batched(unnamed.iterator(BATCH_SIZE), BATCH_SIZE):
        for artifact in batch:
            artifact.filename = _file_name(artifact)
            _extension, artifact.content_type = FILES[artifact.artifact_type]
        artifacts.bulk_update(batch, ["filename", "content_type"])


class Migration(migrations.Migration):
    """Rows only; 0003 changes the columns. Apart, because Postgres refuses to alter a
    table in a transaction that has just changed foreign keys in it."""

    dependencies = [("artifacts", "0001_initial")]

    operations = [migrations.RunPython(forward, back)]
