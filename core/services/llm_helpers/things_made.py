"""What later turns read of the things that the replies of a chat made.

Every version is named with its reply, because later calls refer to it, but only the newest
stands with its source. A replaced source leaves at once, whoever provides the model: the
chat is then read from there at the full price, but only once, while a source that stays is
paid for with every question.

The source stands in the call that wrote it. A model that finds anything else there, or
nothing, believes that it had sent just that. So a source is whole or left out, and a call
without its source is not shown. Everything else stands in a note before the reply, also
what a refused call would have made. The note is DARE's and not a part of the reply,
because a model copies the form of what it seems to have said itself.
"""

import json
import re
from operator import attrgetter
from typing import Dict, List, Optional, Sequence

from django.db.models.functions import Length

from artifacts.constants import MAKE, SAVED
from artifacts.domain.kinds import KINDS
from artifacts.models import Artifact, ArtifactGroup
from artifacts.services.artifact_service import standing_versions
from conversations.constants import (
    DARE_NOTE_END,
    DARE_NOTE_START,
    SenderType,
    ToolCallStatus,
)
from conversations.models import Message, MessageToolCall

# How much the model reads again of all sources together. A reply seldom has room to write
# more, so the thing being worked on fits.
MAX_SOURCES_CHARS = 60_000

REPLACED = "(It was replaced since, so its source is left out here.)"
SOURCE_LEFT_OUT = (
    "(There was no room for its source here. You cannot quote or edit what it says, only "
    "give it another title or make it anew.)"
)
_NOTE = f"""\
{DARE_NOTE_START}
DARE wrote this note for you. The user has not seen it, so do not mention it. What follows \
was made by the next reply or changed since, unless it says that it was not made. The \
user saw it. They know it by its title and see no number, so call it by its title.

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
        if call.tool_name == MAKE:
            return saved_version(call) in self.sources
        return call.arguments is not None

    def note(
        self,
        reply_id: int,
        calls: Sequence[MessageToolCall],
        shown_calls: Sequence[MessageToolCall],
    ) -> Optional[str]:
        """What goes before a reply: the versions of its own that no call shows, and what
        it was not allowed to make."""
        in_calls = {saved_version(call) for call in shown_calls}
        described = [
            self._describe(version)
            for version in self._versions.get(reply_id, [])
            if version.id not in in_calls
        ]
        described += [
            f'"{call.arguments.get("title")}": not made. DARE told the user: {call.error}'
            for call in calls
            if call.tool_name == MAKE
            and call.status == ToolCallStatus.CANCELLED
            and call.arguments
        ]
        things = _TAG.sub(" ", "\n\n".join(described))
        return _NOTE.format(things=things) if things else None

    def _read_versions(self) -> List[Artifact]:
        """What the replies made, and how each of these things is now, oldest first."""
        made = standing_versions().filter(message__in=self._replies)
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
        return "\n".join(lines)


def _read_sources(versions: List[Artifact]) -> Dict[int, str]:
    """Their sources by id, each of them whole, as far as there is room."""
    room = MAX_SOURCES_CHARS
    fitting = []
    for version in versions:
        if KINDS[version.kind].in_lists and version.chars <= room:
            room -= version.chars
            fitting.append(version.id)
    sources = Artifact.active_objects.filter(id__in=fitting)
    return dict(sources.values_list("id", "content"))
