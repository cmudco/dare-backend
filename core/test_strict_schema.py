from enum import Enum
from typing import List, Literal, Optional

from django.test import SimpleTestCase
from pydantic import BaseModel, Field

from core.services.llm_utils.strict_schema import strict_json_schema


class _Item(BaseModel):
    title: str
    kind: Literal["a", "b"]
    note: Optional[str] = None


class _Answer(BaseModel):
    items: List[_Item]
    explicit: bool = False


class _Season(Enum):
    """A time of year."""

    SPRING = "spring"
    FALL = "fall"


class _Trip(BaseModel):
    start: _Season = Field(description="When the trip starts.")
    end: _Season
    longest_stay: _Item = Field(description="Where most nights are spent.")


class StrictJsonSchemaTests(SimpleTestCase):
    def test_nested_models_are_inlined_closed_and_fully_required(self):
        schema = strict_json_schema(_Answer)
        item = schema["properties"]["items"]["items"]

        self.assertNotIn("$defs", schema)
        self.assertEqual(schema["required"], ["items", "explicit"])
        self.assertFalse(schema["additionalProperties"])
        self.assertFalse(item["additionalProperties"])
        self.assertEqual(item["required"], ["title", "kind", "note"])
        self.assertNotIn("default", schema["properties"]["explicit"])

    def test_a_field_named_title_survives_keyword_stripping(self):
        item = strict_json_schema(_Answer)["properties"]["items"]["items"]

        self.assertEqual(item["properties"]["title"], {"type": "string"})

    def test_a_field_of_a_named_type_keeps_its_own_description(self):
        fields = strict_json_schema(_Trip)["properties"]

        self.assertEqual(
            {name: field["description"] for name, field in fields.items()},
            {
                "start": "When the trip starts.",
                "end": "A time of year.",
                "longest_stay": "Where most nights are spent.",
            },
        )
        self.assertEqual(fields["start"]["enum"], ["spring", "fall"])
        self.assertFalse(fields["longest_stay"]["additionalProperties"])
