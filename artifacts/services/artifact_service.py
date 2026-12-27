"""Public persistence helpers for DARE artifacts."""

import hashlib
from typing import Any, Dict, Optional, Tuple

from asgiref.sync import sync_to_async
from django.db import transaction
from django.db.models import QuerySet

from artifacts.constants import SNIPPET_ARTIFACT_SOURCE_TOOL
from artifacts.domain.snippets import snippet_artifact_shape
from artifacts.models import Artifact, ArtifactGroup
from conversations.models import Conversation, Message
from core.services.tool_loop.binding import ArtifactHost


def host_artifacts(host: ArtifactHost) -> QuerySet[Artifact]:
    """The artifacts a turn may reach: those of its own chat or workflow run."""
    if host.conversation is not None:
        return Artifact.active_objects.filter(conversation=host.conversation)
    return Artifact.active_objects.filter(
        workflow_run_step__workflow_run=host.workflow_run_step.workflow_run_id
    )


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


def lock_newest_version(artifact: Artifact) -> Artifact:
    """The newest version of the thing that ``artifact`` is any version of.

    Until the transaction ends, whoever else wants to save a version waits here, then
    finds the one saved meanwhile.
    """
    group = ArtifactGroup.objects.select_for_update().get(id=artifact.group_id)
    return group.versions.latest("version")


@transaction.atomic
def create_artifact_version_sync(artifact: Artifact, **changes: Any) -> Artifact:
    """Save the next version: a copy of the newest one with ``changes``."""
    return lock_newest_version(artifact).create_new_version(**changes)


create_artifact_version = sync_to_async(create_artifact_version_sync)
