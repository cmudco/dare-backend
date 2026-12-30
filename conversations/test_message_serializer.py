from django.test import SimpleTestCase

from conversations.api.serializers import MessageToolCallSerializer


class MessageToolCallSerializerTests(SimpleTestCase):
    def test_tool_call_contract_keeps_arguments_without_raw_result_duplication(self):
        fields = MessageToolCallSerializer.Meta.fields

        self.assertIn("arguments", fields)
        self.assertNotIn("result", fields)
        self.assertNotIn("tool_call_id", fields)
