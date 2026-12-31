"""Tools reach Gemini with the JSON schema they were declared with."""

from django.test import SimpleTestCase

from conversations.models import LLM
from core.services.gemini_service import GeminiService
from dare_tools.services.registry import DareToolRegistry


class GeminiToolTests(SimpleTestCase):
    def test_a_declared_and_a_connected_tool_keep_their_schema(self):
        connected = {
            "type": "function",
            "function": {
                "name": "slack__post_message",
                "description": "Post a message.",
                "parameters": {
                    "type": "object",
                    "properties": {"text": {"type": "string"}},
                    "additionalProperties": False,
                },
            },
        }
        tools = [*DareToolRegistry.schemas(["change"], "gemini"), connected]
        service = GeminiService(LLM(identifier="gemini-4-hydrogen"), api_key="test-key")

        [converted] = service._convert_tools_to_gemini_format(tools)

        self.assertEqual(
            [
                (declared.name, declared.parameters_json_schema)
                for declared in converted.function_declarations
            ],
            [(t["function"]["name"], t["function"]["parameters"]) for t in tools],
        )
