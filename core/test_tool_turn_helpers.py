from types import SimpleNamespace

from django.test import SimpleTestCase

from core.services.llm_helpers.tool_turn_helpers import (
    _history_result_text,
    build_history_tool_turns,
)
from skills.services.library import get_skill


def _row(**overrides):
    defaults = dict(
        status="completed",
        result=None,
        model_text_chars=None,
        model_text_start=None,
        error=None,
        tool_call_id="call-1",
        tool_name="quillmark__render_document",
        origin="mcp",
        server_slug="quillmark",
        round_index=1,
        arguments={},
    )
    defaults.update(overrides)
    return SimpleNamespace(**defaults)


class HistoryResultTextTests(SimpleTestCase):
    def test_empty_completed_result_gets_placeholder(self):
        # Regression: legacy MCP rows persisted NULL results for completed
        # calls; an empty string here gets dropped by the empty-content
        # message filter and orphans the parent tool_calls turn (provider 400).
        self.assertEqual(
            _history_result_text(_row(result=None), "call-1"),
            "(tool completed with no output)",
        )

    def test_whitespace_only_result_gets_placeholder(self):
        self.assertEqual(
            _history_result_text(_row(result="   \n"), "call-1"),
            "(tool completed with no output)",
        )

    def test_failed_row_keeps_its_error(self):
        text = _history_result_text(_row(status="failed", error="boom"), "call-1")
        self.assertEqual(text, "Error: boom")

    def test_long_result_becomes_a_note_that_says_where_to_find_it(self):
        row = _row(
            result='{"truncated": true}',
            model_text_chars=5000,
            model_text_start="x" * 2000,
        )
        text = _history_result_text(row, "call-1")
        self.assertNotIn("xx", text)
        self.assertIn("Full text, 5000 characters", text)
        self.assertIn("tool_call_id: call-1", text)

    def test_an_opened_skill_stays_whole(self):
        row = _row(
            tool_name="use_skill", arguments={"name": "visual"}, model_text_chars=5000
        )
        self.assertEqual(_history_result_text(row, "call-1"), get_skill("visual").text)


class HistoryTurnReplayTests(SimpleTestCase):
    def test_arguments_stand_as_they_were_written(self):
        """Escaped, a text in Urdu takes four times as many characters."""
        row = _row(arguments={"query": "روٹی"})

        [asked, _] = build_history_tool_turns(7, [row])

        self.assertIn("روٹی", asked["tool_calls"][0]["function"]["arguments"])

    def test_every_tool_call_id_keeps_a_nonempty_result_turn(self):
        rows = [
            _row(tool_call_id="call-1", result=None),
            _row(tool_call_id="call-2", result="{}", round_index=2),
        ]
        turns = build_history_tool_turns(7, rows)

        assistant_ids = [
            call["id"]
            for turn in turns
            if turn["role"] == "assistant"
            for call in turn.get("tool_calls", [])
        ]
        tool_turns = {
            turn["tool_call_id"]: turn for turn in turns if turn["role"] == "tool"
        }

        self.assertEqual(sorted(assistant_ids), sorted(tool_turns.keys()))
        for turn in tool_turns.values():
            self.assertTrue(
                turn["content"].strip(),
                f"tool turn {turn['tool_call_id']} has empty content — it "
                "would be dropped by the history filter and orphan its call",
            )
