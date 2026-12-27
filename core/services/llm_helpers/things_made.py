"""What later turns read of the things that the replies of a chat made.

Every version is named with its reply, because later calls refer to it, but only the newest
stands with its source. A replaced source leaves at once, whoever provides the model: the
chat is then read from there at the full price, but only once, while a source that stays is
paid for with every question.

The source stands in the call that wrote it. A model that finds anything else there, or
nothing, believes that it had sent just that, so a call whose source is gone is not shown.
Everything else stands in a note before the reply. The note is DARE's and not a part of the
reply, because a model copies the form of what it seems to have said itself.
"""

import json
import re
from operator import attrgetter
from typing import Dict, List, Optional, Sequence

from django.db.models.functions import Left, Length

from artifacts.constants import MAKE, SAVED
from artifacts.domain.kinds import KINDS
from artifacts.models import Artifact, ArtifactGroup
from conversations.constants import (
    DARE_NOTE_END,
    DARE_NOTE_START,
    SenderType,
    ToolCallStatus,
)
from conversations.models import Message, MessageToolCall

# How much of a source the model reads again: whole pages, so that it can change them by
# their parts.
MAX_SOURCE_CHARS = 24_000
# The same for all of them together. The newest thing always fits, and that is the one
# being worked on.
MAX_SOURCES_CHARS = 60_000

REPLACED = "(It was replaced since, so its source is left out here.)"
SOURCE_LEFT_OUT = (
    "(Its source is left out here, because newer ones took the room. You cannot quote or "
    "edit what it says, only make it anew.)"
)
_NOTE = f"""\
{DARE_NOTE_START}
DARE wrote this note for you. The user has not seen it, so do not mention it. What follows \
was made by the next reply or changed since. The user saw it. They know it by its title \
and see no number, so call it by its title.

{{things}}
{DARE_NOTE_END}"""
# Whoever wrote a title or a source could end the note with one, and go on as the user.
_TAG = re.compile(r"<\s*/?\s*dare-note\s*>", re.IGNORECASE)


def saved_version(call: MessageToolCall) -> Optional[int]:
    """The id of the version whose source this call wrote, if it saved one."""
    if call.tool_name != MAKE:
        return None
    return json.loads(call.result or "{}").get(SAVED)


class ThingsMade:
    """What the replies among ``messages`` made, as the next turn reads it."""

    def __init__(self, messages: List[Message]) -> None:
        self._replies = [
            message
            for message in messages
            if message.sender_type == SenderType.AI_ASSISTANT
        ]
        self._versions: Dict[int, List[Artifact]] = {}  # by reply, oldest first
        versions = self._read_versions()
        for version in versions:
            self._versions.setdefault(self._reply_of(version), []).append(version)
        newest = {version.group_id: version for version in versions}
        self._newest = {version.id for version in newest.values()}
        self.sources = _read_sources(
            sorted(newest.values(), key=attrgetter("id"), reverse=True)
        )

    def can_show(self, call: MessageToolCall) -> bool:
        """Whether a call can stand in the history as the model wrote it."""
        wrote_a_source = call.tool_name == MAKE and call.status in (
            ToolCallStatus.COMPLETED,
            ToolCallStatus.FAILED,
        )
        return not wrote_a_source or saved_version(call) in self.sources

    def note(
        self, reply_id: int, shown_calls: Sequence[MessageToolCall]
    ) -> Optional[str]:
        """What goes before a reply: the versions of its own that no call shows."""
        in_calls = {saved_version(call) for call in shown_calls}
        described = [
            self._describe(version)
            for version in self._versions.get(reply_id, [])
            if version.id not in in_calls
        ]
        return _NOTE.format(things="\n\n".join(described)) if described else None

    def _read_versions(self) -> List[Artifact]:
        """What the replies made, and how each of these things is now, oldest first."""
        made = Artifact.active_objects.filter(message__in=self._replies)
        things = ArtifactGroup.active_objects.filter(versions__in=made)
        newest = Artifact.active_objects.filter(id__in=things.values("latest_version"))
        return list(
            (made | newest)
            .annotate(chars=Length("content"))
            .defer("content")
            .order_by("id")
        )

    def _reply_of(self, version: Artifact) -> int:
        """The id of the reply that a version stands with.

        An edit by hand belongs to the reply of the version it corrected, which may be
        long past. It stands with the last reply before it, so that the newest version of
        a thing also comes last.
        """
        ids = [reply.id for reply in self._replies]
        if version.source_tool and version.message_id in ids:
            return version.message_id
        earlier = [
            reply.id
            for reply in self._replies
            if reply.created_at <= version.created_at
        ]
        return (earlier or ids[:1])[-1]

    def _describe(self, version: Artifact) -> str:
        by_hand = "" if version.source_tool else ", edited by the user"
        lines = [
            f'"{version.title}": artifact {version.id}, {version.kind}, '
            f"version {version.version}{by_hand}"
        ]
        if KINDS[version.kind].in_lists:
            why_not = SOURCE_LEFT_OUT if version.id in self._newest else REPLACED
            lines.append(self.sources.get(version.id, why_not))
        return _TAG.sub(" ", "\n".join(lines))


def _read_sources(versions: List[Artifact]) -> Dict[int, str]:
    """Their sources by id, the long ones cut off, as far as there is room."""
    room = MAX_SOURCES_CHARS
    fitting = []
    for version in versions:
        chars = min(version.chars, MAX_SOURCE_CHARS)
        if KINDS[version.kind].in_lists and chars <= room:
            room -= chars
            fitting.append(version.id)
    starts = Artifact.active_objects.filter(id__in=fitting).values_list(
        "id", Left("content", MAX_SOURCE_CHARS), Length("content")
    )
    return {
        version_id: (
            start
            if chars <= MAX_SOURCE_CHARS
            else f"{start}\n... [truncated, {chars} total chars]"
        )
        for version_id, start, chars in starts
    }
