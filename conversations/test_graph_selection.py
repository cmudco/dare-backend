"""A chat turn carries the knowledge graphs the user picked into retrieval."""

from types import SimpleNamespace

from django.test import SimpleTestCase

from conversations.services.message_validation_service import MessageValidationService
from core.services.dtos.builder import LLMQueryRequestBuilder


def context_for(payload):
    return LLMQueryRequestBuilder.from_message_data(
        message="Who shared an attorney?",
        user=None,
        llm=SimpleNamespace(provider="openai", supports_tools=True),
        message_data=MessageValidationService.validate_and_parse(
            {"message": "Who shared an attorney?", **payload}
        ),
    ).context


class GraphSelectionTests(SimpleTestCase):
    def test_picked_graphs_reach_the_retrieval_context(self):
        self.assertEqual(context_for({"graph_ids": [11]}).graph_ids, [11])

    def test_a_turn_without_a_picked_graph_uses_none(self):
        self.assertEqual(context_for({"embedding_ids": [4]}).graph_ids, [])
