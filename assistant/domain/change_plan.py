"""What a plan of changes may hold.

The tool's schema has checked the form of what the model wrote; this adds what each
type of change needs, as typed actions or as errors the model can correct.
"""

from dataclasses import dataclass
from typing import Any, Dict, Iterator, List, Mapping, Optional, Tuple

from assistant.constants import PLAN_NAME_MAX_LENGTH, SUMMARY_MAX_LENGTH
from assistant.constants import ProposalActionType as Type
from assistant.domain.agent_draft import AgentDraft, parse_agent_draft
from projects.constants import PROJECT_NAME_MAX_LENGTH

FOLDER, TAG, PROJECT, GRAPH, AGENT = (
    "folder",
    "tag",
    "project",
    "knowledge graph",
    "agent",
)


@dataclass(frozen=True)
class Shape:
    """What a type of change is about, and which ids it takes."""

    # What its name is the name of; none when it takes no name.
    noun: str = ""
    # Whether that is there already: True, False for only a new one, None for either.
    exists: Optional[bool] = None
    files: bool = False
    chats: bool = False
    # Without files these make the folder or tag alone.
    may_be_empty: bool = False
    # Whether the card shows a description, which is the model's own text.
    is_described: bool = False


SHAPES: Mapping[str, Shape] = {
    Type.ADD_TO_FOLDER: Shape(FOLDER, files=True, may_be_empty=True),
    Type.REMOVE_FROM_FOLDER: Shape(FOLDER, exists=True, files=True),
    Type.ADD_TAG: Shape(TAG, files=True, may_be_empty=True),
    Type.REMOVE_TAG: Shape(TAG, exists=True, files=True),
    Type.DELETE_FILES: Shape(files=True),
    Type.REPROCESS_FILES: Shape(files=True),
    Type.CREATE_PROJECT: Shape(PROJECT, exists=False, is_described=True),
    Type.ADD_TO_PROJECT: Shape(PROJECT, files=True, chats=True),
    Type.REMOVE_FROM_PROJECT: Shape(PROJECT, exists=True, files=True, chats=True),
    Type.DELETE_PROJECT: Shape(PROJECT, exists=True),
    Type.DELETE_CONVERSATIONS: Shape(chats=True),
    Type.SEARCH_FILES_IN_CHATS: Shape(chats=True),
    Type.ADD_GRAPH_TO_CHATS: Shape(GRAPH, exists=True, chats=True),
    Type.REMOVE_GRAPH_FROM_CHATS: Shape(GRAPH, exists=True, chats=True),
    Type.CREATE_AGENT: Shape(AGENT, exists=False, is_described=True),
}


@dataclass(frozen=True)
class PlannedAction:
    type: str
    name: str
    description: str
    file_ids: Tuple[int, ...]
    conversation_ids: Tuple[str, ...]
    agent: Optional[AgentDraft] = None

    @property
    def shape(self) -> Shape:
        return SHAPES[self.type]


@dataclass(frozen=True)
class ChangePlan:
    summary: str
    actions: Tuple[PlannedAction, ...]

    @property
    def file_ids(self) -> frozenset:
        return frozenset(i for action in self.actions for i in action.file_ids)

    @property
    def conversation_ids(self) -> frozenset:
        return frozenset(i for action in self.actions for i in action.conversation_ids)


def parse_change_plan(arguments: Dict[str, Any]) -> Tuple[ChangePlan, List[str]]:
    actions, errors = [], []
    for index, entry in enumerate(arguments["actions"], start=1):
        label = f"Action {index} ({entry['type']})"
        shape = SHAPES[entry["type"]]
        sets_up_agent = shape.noun == AGENT and "agent" in entry
        agent = parse_agent_draft(entry["agent"]) if sets_up_agent else None
        described = agent.description if agent else entry.get("description", "").strip()
        action = PlannedAction(
            type=entry["type"],
            name=entry.get("name", "").strip(),
            description=described if shape.is_described else "",
            file_ids=tuple(dict.fromkeys(entry.get("file_ids", ()))),
            conversation_ids=tuple(dict.fromkeys(entry.get("conversation_ids", ()))),
            agent=agent,
        )
        errors.extend(f"{label} {problem}." for problem in _problems(action))
        actions.append(action)
    summary = arguments.get("summary", "").strip()[:SUMMARY_MAX_LENGTH]
    return ChangePlan(summary=summary, actions=tuple(actions)), errors


def _problems(action: PlannedAction) -> Iterator[str]:
    shape = action.shape
    longest = PROJECT_NAME_MAX_LENGTH if shape.noun == PROJECT else PLAN_NAME_MAX_LENGTH
    if shape.noun and not 0 < len(action.name) <= longest:
        yield f"needs a name of 1-{longest} characters"
    if action.file_ids and not shape.files:
        yield "takes no file_ids"
    if action.conversation_ids and not shape.chats:
        yield "takes no conversation_ids"
    wanted = ["file_ids"] * shape.files + ["conversation_ids"] * shape.chats
    has_ids = action.file_ids or action.conversation_ids
    if wanted and not has_ids and not shape.may_be_empty:
        yield f"needs {' or '.join(wanted)}"
    if shape.noun == AGENT and action.agent is None:
        yield "needs an agent"
