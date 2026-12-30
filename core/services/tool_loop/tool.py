'''A tool the model can call: typed arguments and one function.

    class FindParkArguments(BaseModel):
        """Look up a national park and its number of visitors."""

        name: str = Field(description="Without 'National Park'.")
        year: int | None = Field(None, description="Null for the latest numbers.")

    async def find_park(arguments: FindParkArguments, turn: ToolTurn) -> str:
        park = await parks.find(arguments.name, arguments.year)
        if park is None:
            raise ToolError(f'There is no park called "{arguments.name}".')
        return f"{park.name} had {park.visitors:,} visitors."

    FIND_PARK = Tool(name="find_park", arguments=FindParkArguments, run=find_park)

The model reads the docstring, those of nested models and the field descriptions, so
write them for it. Its schema requires every field: an optional one is ``X | None``.
A field with ``exclude=True`` is large and saved elsewhere, so the call is shown and kept
without it.
'''

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, Generic, TypeVar

from pydantic import BaseModel, ValidationError

from core.services.llm_utils.strict_schema import strict_json_schema
from core.services.tool_loop.binding import ArtifactHost

Arguments = TypeVar("Arguments", bound=BaseModel)


def tool_name(schema: dict[str, Any]) -> str | None:
    """The name in a schema, in OpenAI's format or in Claude's. A tool that the provider
    runs itself may have none."""
    return (schema.get("function") or schema).get("name")


class ToolError(Exception):
    """Why a tool did not do what was asked, in words the model can act on."""


@dataclass(frozen=True)
class ToolTurn:
    """What a running tool may know about the turn that called it."""

    host: ArtifactHost
    send: Callable[[dict[str, Any]], Awaitable[None]]  # one event, to the browser
    position: int  # characters of the reply before this call
    is_watched: bool  # someone has the chat open
    # What the tool wants kept in the call's result, beside what the model reads.
    kept: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class Tool(Generic[Arguments]):
    name: str
    arguments: type[Arguments]
    run: Callable[[Arguments, ToolTurn], Awaitable[str]]  # returns what the model reads

    def __post_init__(self) -> None:
        if not self.arguments.__doc__:
            raise TypeError(
                f'Tool "{self.name}" has no description: '
                f"{self.arguments.__name__} needs a docstring."
            )

    @property
    def openai_schema(self) -> dict[str, Any]:
        return {"type": "function", "function": self._schema("parameters")}

    @property
    def claude_schema(self) -> dict[str, Any]:
        return self._schema("input_schema")

    def _schema(self, parameters_key: str) -> dict[str, Any]:
        parameters = strict_json_schema(self.arguments)
        return {
            "name": self.name,
            "description": parameters.pop("description"),
            parameters_key: parameters,
        }

    def recorded(self, arguments: dict[str, Any]) -> dict[str, Any]:
        """The arguments as they are shown and kept: without excluded fields."""
        fields = self.arguments.model_fields
        excluded = {name for name, field in fields.items() if field.exclude}
        return {name: arguments[name] for name in arguments if name not in excluded}

    async def call(self, arguments: dict[str, Any], turn: ToolTurn) -> str:
        """Check what the model wrote and run; it gets to read any ``ToolError``."""
        try:
            # Without "forbid", a misspelled optional argument is dropped in silence.
            typed = self.arguments.model_validate(arguments, extra="forbid")
        except ValidationError as error:
            raise ToolError(f"{self.name} did not run. {_explain(error)}") from error
        return await self.run(typed, turn)


def _explain(error: ValidationError) -> str:
    """Pydantic's own text also has links and type names, which help no model."""
    problems = []
    for problem in error.errors():
        field = ".".join(map(str, problem["loc"])) or "arguments"
        problems.append(f"{field}: {problem['msg'].removeprefix('Value error, ')}")
    return "; ".join(problems)
