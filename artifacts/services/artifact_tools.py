"""The three tools a model makes things with, the same for every provider."""

from typing import Literal, get_args

from asgiref.sync import sync_to_async
from django.db import transaction
from pydantic import BaseModel, Field, model_validator

from artifacts.constants import CHANGE, MAKE, SAVED, USE_SKILL, ArtifactKind
from artifacts.domain.edits import Edit, EditError, apply_edits
from artifacts.models import Artifact
from artifacts.services.artifact_service import (
    create_artifact_sync,
    create_artifact_version_sync,
    host_artifacts,
    lock_newest_version,
)
from artifacts.services.events import send_artifact
from artifacts.services.reports import expect_report
from core.services.tool_loop.binding import ArtifactHost
from core.services.tool_loop.tool import Tool, ToolError, ToolTurn
from skills.services.library import get_skill, list_skills

_MADE = "Made as artifact {id}. "
_NEXT_VERSION = (
    "Saved as version {version} of the same thing, now artifact {id}. It stands in place "
    "of the one before. "
)
_SEEN_IN_REPLY = "The user sees it. "
_SEEN = "The user sees it, with a button to download it. "
_UNCONFIRMED = "Nobody has confirmed yet that it works. "
_IN_THE_REPLY = (
    "In your reply, call it by its title, because the user sees no number. They have it in "
    "front of them, so leave it to them how it turned out: say neither that it fits or "
    "works, nor that you have not opened or checked it. Do not link to it or repeat its "
    "content."
)
_AROUND_A_VISUAL = (
    "It is part of your reply, so go on as after a sentence of your own: at most two "
    "sentences that help the reader further, such as a tip. Never say that you made it, "
    "what it shows, what it leaves out, whether it works, or a number."
)
_FAILED = (
    "Artifact {id} was saved, but it failed in the user's browser: {error}\n"
    "Put it right with change, or with make and replaces {id}."
)

# The browser runs these in the locked frame and reports whether that worked.
MadeKind = Literal[
    ArtifactKind.VISUAL, ArtifactKind.PAGE, ArtifactKind.SLIDES, ArtifactKind.DOCUMENT
]


class UseSkillArguments(BaseModel):
    """Open a skill's instructions before making something."""

    name: str


class MakeArguments(BaseModel):
    """Make something the user can see, open or download."""

    kind: MadeKind
    title: str = Field(min_length=1, max_length=200)
    source: str = Field(min_length=1, exclude=True)
    replaces: int | None = Field(
        None, description="Id of the artifact to replace, null for something new."
    )


class ChangeArguments(BaseModel):
    """Change parts of something you made, its title, or both."""

    artifact_id: int
    title: str | None = Field(
        None,
        max_length=200,
        description="The new title, null to keep it. When the source shows the title "
        "too, edit it there as well.",
    )
    edits: list[Edit] = []

    @model_validator(mode="after")
    def check_that_something_changes(self) -> "ChangeArguments":
        if not self.title and not self.edits:
            raise ValueError("give a new title, edits or both")
        return self


async def use_skill(arguments: UseSkillArguments, turn: ToolTurn) -> str:
    try:
        return get_skill(arguments.name).text
    except KeyError as error:
        names = ", ".join(skill.name for skill in list_skills())
        raise ToolError(
            f'There is no skill "{arguments.name}". The skills are: {names}.'
        ) from error


async def make(arguments: MakeArguments, turn: ToolTurn) -> str:
    return await _show(await _save_made(arguments, turn), turn)


async def change(arguments: ChangeArguments, turn: ToolTurn) -> str:
    try:
        changed = await _save_changed(arguments, turn)
    except EditError as error:
        raise ToolError(str(error)) from error
    return await _show(changed, turn)


@sync_to_async
def _save_made(arguments: MakeArguments, turn: ToolTurn) -> Artifact:
    host = turn.host
    made = {
        "kind": arguments.kind,
        "title": arguments.title,
        "content": arguments.source,
        # Of a code block or a PDF that it replaces, nothing stays.
        "language": None,
        "metadata": {},
        "message": host.message,
        "position": turn.position,
        "source_tool": MAKE,
    }
    if arguments.replaces is not None:
        return create_artifact_version_sync(_find(arguments.replaces, host), **made)
    return create_artifact_sync(
        conversation=host.conversation, workflow_run_step=host.workflow_run_step, **made
    )


@sync_to_async
@transaction.atomic
def _save_changed(arguments: ChangeArguments, turn: ToolTurn) -> Artifact:
    host = turn.host
    newest = lock_newest_version(_find(arguments.artifact_id, host))
    return newest.create_new_version(
        title=arguments.title or newest.title,
        content=apply_edits(newest.content, arguments.edits),
        message=host.message,
        position=turn.position,
        source_tool=CHANGE,
    )


def _find(artifact_id: int, host: ArtifactHost) -> Artifact:
    """Any version of a thing, as long as this chat or workflow run made it."""
    artifact = host_artifacts(host).filter(id=artifact_id).first()
    if artifact is None:
        raise ToolError(f"There is no artifact {artifact_id} here.")
    return artifact


async def _show(artifact: Artifact, turn: ToolTurn) -> str:
    """Send a new version to the browser and tell the model what became of it."""
    turn.kept[SAVED] = artifact.id
    with expect_report(artifact.id) as wait_for_report:
        await send_artifact(artifact, turn.host, turn.send)
        will_report = turn.is_watched and artifact.kind in get_args(MadeKind)
        report = await wait_for_report() if will_report else None
    if report and report.error:
        raise ToolError(_FAILED.format(id=artifact.id, error=report.error))
    if artifact.kind == ArtifactKind.VISUAL:
        seen, in_the_reply = _SEEN_IN_REPLY, _AROUND_A_VISUAL
    else:
        seen, in_the_reply = _SEEN, _IN_THE_REPLY
    saved = _MADE if artifact.version == 1 else _NEXT_VERSION
    saved = saved.format(id=artifact.id, version=artifact.version)
    return saved + (seen if report else _UNCONFIRMED) + in_the_reply


ARTIFACT_TOOLS = (
    Tool(name=USE_SKILL, arguments=UseSkillArguments, run=use_skill),
    Tool(name=MAKE, arguments=MakeArguments, run=make),
    Tool(name=CHANGE, arguments=ChangeArguments, run=change),
)
