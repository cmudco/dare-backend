"""Public persistence helpers for DARE artifacts."""

import hashlib
from collections.abc import Iterable, Mapping
from typing import Any, Dict, List, Optional, Tuple

from asgiref.sync import sync_to_async
from django.db import transaction
from django.db.models import Exists, OuterRef, QuerySet

from artifacts.constants import SNIPPET_ARTIFACT_SOURCE_TOOL
from artifacts.domain.snippets import snippet_artifact_shape
from artifacts.models import Artifact, ArtifactGroup
from conversations.models import Conversation, Message
from core.services.tool_loop.binding import ArtifactHost

# A copy of a version is another version, under another reply in another chat.
COPIED_WITH_A_CHAT = (
    "title",
    "content",
    "kind",
    "language",
    "position",
    "source_tool",
    "metadata",
)


def host_artifacts(host: ArtifactHost) -> QuerySet[Artifact]:
    """The artifacts a turn may reach: those of its own chat or workflow run."""
    if host.conversation is not None:
        return Artifact.active_objects.filter(conversation=host.conversation)
    return Artifact.active_objects.filter(
        workflow_run_step__workflow_run=host.workflow_run_step.workflow_run_id
    )


def standing_versions() -> QuerySet[Artifact]:
    """All but the drafts. Whoever asks what a reply made starts from here, because a
    draft still names the reply whose earlier answer made it."""
    return Artifact.active_objects.filter(is_draft=False)


def last_versions_in(replies: Iterable) -> QuerySet[Artifact]:
    """Of each thing that each of these replies worked on, the version it made last."""
    later = standing_versions().filter(
        message=OuterRef("message"), group=OuterRef("group"), id__gt=OuterRef("id")
    )
    return standing_versions().filter(~Exists(later), message__in=replies)


def visible_artifacts(conversation: Conversation, user) -> QuerySet[Artifact]:
    """What ``user`` sees of what was made in a chat that they may read.

    The owner sees everything. Anyone else sees what the replies they can read made
    last, so no text that was corrected since, no drafts, no code blocks the owner
    opened and nothing of a deleted reply.
    """
    if conversation.user == user:
        return conversation.artifacts.all()
    return last_versions_in(conversation.messages.all())


def with_listed_content(versions: QuerySet[Artifact]) -> List[Artifact]:
    """The versions, with the content of those that a list sends whole and no other: a
    chat can hold megabytes of PDFs and older versions."""
    listed = list(versions.select_related("conversation", "group").defer("content"))
    whole = {version.id: version for version in listed if version.is_sent_whole}
    contents = Artifact.active_objects.filter(id__in=whole).values_list("id", "content")
    for version_id, content in contents:
        whole[version_id].content = content
    return listed


def create_artifact_sync(
    *,
    conversation: Optional[Conversation],
    message: Optional[Message],
    title: str,
    content: str,
    kind: str,
    source_tool: str,
    language: Optional[str] = None,
    position: Optional[int] = None,
    metadata: Optional[Dict[str, Any]] = None,
    workflow_run_step=None,
) -> Artifact:
    """Create an artifact and its version group atomically.

    Exactly one host anchors the artifact: a chat ``conversation`` (with an
    optional ``message``) or a ``workflow_run_step``.
    """
    with transaction.atomic():
        group = ArtifactGroup.active_objects.create(
            conversation=conversation,
            workflow_run_step=workflow_run_step,
            base_title=title,
        )
        artifact = Artifact.active_objects.create(
            conversation=conversation,
            workflow_run_step=workflow_run_step,
            message=message,
            group=group,
            title=title,
            content=content,
            kind=kind,
            language=language,
            position=position,
            source_tool=source_tool,
            metadata=metadata or {},
        )
        group.latest_version = artifact
        group.save(update_fields=["latest_version"])
    return artifact


create_artifact = sync_to_async(create_artifact_sync)


def open_snippet_artifact(
    *, message: Message, language: str, content: str
) -> Tuple[Artifact, bool]:
    """Return the artifact for a message's code block, creating it on first open.

    A block is keyed by (message, hash of its original code), so reopening it
    returns the newest saved version instead of a fresh copy.
    """
    source_hash = hashlib.sha256(f"{language}\n{content}".encode()).hexdigest()
    existing = (
        Artifact.active_objects.filter(
            conversation_id=message.conversation_id,
            source_tool=SNIPPET_ARTIFACT_SOURCE_TOOL,
            metadata__source_message_id=message.id,
            metadata__source_hash=source_hash,
        )
        .select_related("group__latest_version")
        .first()
    )
    if existing:
        return existing.group.latest_version or existing, False

    shape = snippet_artifact_shape(language, content)
    artifact = create_artifact_sync(
        conversation=message.conversation,
        message=None,
        title=shape.title,
        content=content,
        kind=shape.kind,
        source_tool=SNIPPET_ARTIFACT_SOURCE_TOOL,
        language=shape.language,
        metadata={"source_message_id": message.id, "source_hash": source_hash},
    )
    return artifact, True


@transaction.atomic
def turn_into_drafts(message: Message) -> None:
    """Before a reply is written anew: what it had made stays with the owner as a draft.

    Each thing goes back to the newest version that a reply still stands for, because the
    new answer has to start from what the old one started from.
    """
    drafts = standing_versions().filter(message=message)
    groups = list(
        ArtifactGroup.objects.select_for_update().filter(
            id__in=drafts.values("group_id")
        )
    )
    drafts.update(is_draft=True)
    for group in groups:
        standing = standing_versions().filter(group=group).exclude(message=None)
        newest = standing.order_by("version").last()
        if newest:
            group.latest_version = newest
            group.save(update_fields=["latest_version", "updated_at"])


@transaction.atomic
def copy_artifacts(replies: Mapping[int, Message]) -> None:
    """Give a copied chat what each of its replies had made last.

    ``replies`` has the copies by the ids of the replies they were copied from. What
    several replies worked on is one thing in the copy too.
    """
    copies: Dict[int, Artifact] = {}
    for version in last_versions_in(list(replies)).order_by("id"):
        reply = replies[version.message_id]
        made = {field: getattr(version, field) for field in COPIED_WITH_A_CHAT}
        thing = copies.get(version.group_id)
        copies[version.group_id] = (
            create_artifact_version_sync(thing, message=reply, **made)
            if thing
            else create_artifact_sync(
                conversation=reply.conversation, message=reply, **made
            )
        )


def _lock_group(artifact: Artifact) -> ArtifactGroup:
    """Until the transaction ends, whoever else wants to save a version waits here, then
    finds the one saved meanwhile."""
    return ArtifactGroup.objects.select_for_update().get(id=artifact.group_id)


def lock_newest_version(artifact: Artifact) -> Artifact:
    """The newest version of the thing that ``artifact`` is any version of."""
    return _lock_group(artifact).latest_version


@transaction.atomic
def create_artifact_version_sync(artifact: Artifact, **changes: Any) -> Artifact:
    """Save the next version: a copy of the newest one with ``changes``."""
    return lock_newest_version(artifact).create_new_version(**changes)


create_artifact_version = sync_to_async(create_artifact_version_sync)


@transaction.atomic
def edit_by_hand(artifact: Artifact, content: str) -> Artifact:
    """Save the next version: a copy of the one that was open, which may be an older one
    or a draft, with the text as its owner corrected it."""
    _lock_group(artifact)
    # Its reply may have been written anew while we waited.
    artifact.refresh_from_db(fields=["is_draft"])
    return artifact.create_new_version(content=content)
