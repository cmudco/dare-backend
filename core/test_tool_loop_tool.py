"""One tool, declared as typed arguments and a function, seen from both sides."""

from typing import Literal

from django.test import SimpleTestCase
from pydantic import BaseModel, Field, model_validator

from core.services.dtos import ToolCallRequest
from core.services.tool_loop.binding import ArtifactHost
from core.services.tool_loop.tool import Tool, ToolError, ToolTurn


class Stop(BaseModel):
    """One park on the way."""

    park: str
    nights: int = Field(ge=1)


class PlanTripArguments(BaseModel):
    """Plan a road trip through national parks."""

    season: Literal["spring", "fall"]
    stops: list[Stop] = Field(description="In driving order.")
    replaces: int | None = Field(None, description="Id of the trip to replace.")

    @model_validator(mode="after")
    def check_length(self):
        if sum(stop.nights for stop in self.stops) > 14:
            raise ValueError("a trip has at most 14 nights")
        return self


async def plan_trip(arguments: PlanTripArguments, turn: ToolTurn) -> str:
    parks = ", ".join(stop.park for stop in arguments.stops)
    return f"{parks} in {arguments.season}, asked for at {turn.position}."


PLAN_TRIP = Tool(name="plan_trip", arguments=PlanTripArguments, run=plan_trip)

PARAMETERS = {
    "type": "object",
    "properties": {
        "season": {"type": "string", "enum": ["spring", "fall"]},
        "stops": {
            "type": "array",
            "description": "In driving order.",
            "items": {
                "type": "object",
                "description": "One park on the way.",
                "properties": {
                    "park": {"type": "string"},
                    "nights": {"type": "integer", "minimum": 1},
                },
                "required": ["park", "nights"],
                "additionalProperties": False,
            },
        },
        "replaces": {
            "anyOf": [{"type": "integer"}, {"type": "null"}],
            "description": "Id of the trip to replace.",
        },
    },
    "required": ["season", "stops", "replaces"],
    "additionalProperties": False,
}


class ToolSchemaTests(SimpleTestCase):
    def test_openai_format(self):
        self.assertEqual(
            PLAN_TRIP.openai_schema,
            {
                "type": "function",
                "function": {
                    "name": "plan_trip",
                    "description": "Plan a road trip through national parks.",
                    "parameters": PARAMETERS,
                },
            },
        )

    def test_claude_format(self):
        self.assertEqual(
            PLAN_TRIP.claude_schema,
            {
                "name": "plan_trip",
                "description": "Plan a road trip through national parks.",
                "input_schema": PARAMETERS,
            },
        )

    def test_a_tool_without_a_description_cannot_be_declared(self):
        class Undescribed(BaseModel):
            season: str

        with self.assertRaisesRegex(TypeError, "plan_trip.*Undescribed"):
            Tool(name="plan_trip", arguments=Undescribed, run=plan_trip)

    def test_an_excluded_field_is_asked_for_but_not_recorded(self):
        class NoteArguments(BaseModel):
            """Write a note about a park."""

            park: str
            text: str = Field(exclude=True)

        tool = Tool(name="write_note", arguments=NoteArguments, run=plan_trip)

        parameters = tool.claude_schema["input_schema"]
        self.assertEqual(parameters["required"], ["park", "text"])
        written = {"park": "Zion", "text": "Go early.", "mood": "calm"}
        self.assertEqual(tool.recorded(written), {"park": "Zion", "mood": "calm"})


class ReadingArgumentsTests(SimpleTestCase):
    def test_only_what_is_no_object_cannot_be_read(self):
        for written, cut_off, read in (
            ('{"park": "Zion"}', False, {"park": "Zion"}),
            ('{"park": "Zi', False, None),
            ('["Zion"]', False, None),
            ("null", False, {}),
            ("", False, {}),
            # Cut off before the first argument, and right after the last.
            ("", True, None),
            ('{"park": "Zion"}', True, {"park": "Zion"}),
        ):
            with self.subTest(written=written, cut_off=cut_off):
                call = ToolCallRequest("1", "find_park", written, cut_off=cut_off)
                self.assertEqual(call.parsed_arguments, read)


class ToolCallTests(SimpleTestCase):
    turn = ToolTurn(host=ArtifactHost(), send=None, position=7, is_watched=False)

    async def refusal(self, arguments: dict) -> str:
        with self.assertRaises(ToolError) as caught:
            await PLAN_TRIP.call(arguments, self.turn)
        return str(caught.exception)

    async def test_runs_with_typed_arguments_and_the_turn(self):
        stops = [{"park": "Zion", "nights": 2}, {"park": "Arches", "nights": 1}]

        answer = await PLAN_TRIP.call({"season": "fall", "stops": stops}, self.turn)

        self.assertEqual(answer, "Zion, Arches in fall, asked for at 7.")

    async def test_wrong_arguments_are_explained_field_by_field(self):
        stops = [{"park": "Zion", "nights": 2}, {"park": "Arches"}]

        refusal = await self.refusal({"season": "winter", "stops": stops})

        self.assertIn("season: Input should be 'spring' or 'fall'", refusal)
        self.assertIn("stops.1.nights: Field required", refusal)
        self.assertNotIn("pydantic", refusal)
        self.assertNotIn("type=", refusal)

    async def test_a_rule_over_several_fields_is_explained_too(self):
        stops = [{"park": "Zion", "nights": 20}]

        refusal = await self.refusal({"season": "fall", "stops": stops})

        self.assertIn("arguments: a trip has at most 14 nights", refusal)

    async def test_an_argument_the_tool_does_not_have_is_refused(self):
        stops = [{"park": "Zion", "nights": 2, "night": 3}]

        refusal = await self.refusal({"season": "fall", "stops": stops, "replace": 12})

        self.assertIn("stops.0.night: Extra inputs are not permitted", refusal)
        self.assertIn("replace: Extra inputs are not permitted", refusal)
