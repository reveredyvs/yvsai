"""Shapes a turn can leave behind, and the guards that outlast one turn."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.core.harness import call_outcome, looks_truncated, repeat_key
from yvsai.core.client import Message, close_tool_tail  # noqa: E402


def _call(cid="c1", name="bash", args="{}"):
    return {
        "id": cid,
        "type": "function",
        "function": {"name": name, "arguments": args},
    }


class ATranscriptMayNotEndOnAToolMessage(unittest.TestCase):
    def test_a_tool_tail_is_closed(self):
        msgs = [
            Message("user", "go"),
            Message("assistant", "", tool_calls=[_call()]),
            Message("tool", "out", tool_call_id="c1", name="bash"),
        ]
        self.assertTrue(close_tool_tail(msgs))
        self.assertEqual(msgs[-1].role, "assistant")
        self.assertTrue(msgs[-1].content.strip())

    def test_it_mutates_in_place_so_the_saved_session_has_it(self):
        # The point is the persisted transcript, not one request:
        # /resume of a session saved mid-round hits the same wall.
        msgs = [Message("tool", "out", tool_call_id="c1", name="bash")]
        close_tool_tail(msgs)
        self.assertEqual(len(msgs), 2)

    def test_an_assistant_tail_is_left_alone(self):
        msgs = [Message("user", "go"), Message("assistant", "done")]
        self.assertFalse(close_tool_tail(msgs))
        self.assertEqual(len(msgs), 2)

    def test_an_empty_history_is_left_alone(self):
        msgs: list = []
        self.assertFalse(close_tool_tail(msgs))
        self.assertEqual(msgs, [])

    def test_it_is_not_run_mid_round(self):
        from yvsai.core.client import repair_history

        msgs = [
            Message("assistant", "", tool_calls=[_call()]),
            Message("tool", "out", tool_call_id="c1", name="bash"),
        ]
        self.assertEqual(repair_history(msgs)[-1].role, "tool")


class TheRepeatGuardSurvivesReordering(unittest.TestCase):
    def test_key_order_does_not_make_a_new_call(self):
        a = repeat_key("bash", '{"a": 1, "b": 2}')
        b = repeat_key("bash", '{"b": 2, "a": 1}')
        self.assertEqual(a, b)

    def test_whitespace_does_not_either(self):
        self.assertEqual(
            repeat_key("bash", '{"a":1}'), repeat_key("bash", '{ "a" : 1 }')
        )

    def test_a_different_value_is_a_different_call(self):
        self.assertNotEqual(
            repeat_key("bash", '{"a": 1}'), repeat_key("bash", '{"a": 2}')
        )

    def test_a_different_tool_is_a_different_call(self):
        self.assertNotEqual(repeat_key("bash", "{}"), repeat_key("grep", "{}"))

    def test_unparseable_arguments_still_key_on_themselves(self):
        # Falls back to the raw text rather than collapsing every
        # broken call onto one key, which would block the second one as
        # a repeat.
        self.assertNotEqual(
            repeat_key("bash", '{"a": tru'), repeat_key("bash", '{"b": fal')
        )

    def test_a_dict_and_its_json_agree(self):
        self.assertEqual(
            repeat_key("bash", {"a": 1}), repeat_key("bash", '{"a": 1}')
        )


class FinishReasonCanLie(unittest.TestCase):
    def test_arguments_that_stop_mid_string(self):
        self.assertTrue(looks_truncated('{"command": "git comm'))

    def test_arguments_that_stop_mid_object(self):
        self.assertTrue(looks_truncated('{"path": "x.py", "content": "line'))

    def test_a_complete_object_is_not_truncated(self):
        self.assertFalse(looks_truncated('{"command": "ls"}'))
        self.assertFalse(looks_truncated("{}"))
        self.assertFalse(looks_truncated("  {}  "))

    def test_empty_arguments_are_not_truncated(self):
        # A call with no arguments at all is the other failure, and
        # truncation_note already owns it.
        self.assertFalse(looks_truncated(""))
        self.assertFalse(looks_truncated(None))

    def test_valid_json_is_never_called_truncated(self):
        self.assertFalse(looks_truncated('"a string"'))
        self.assertFalse(looks_truncated("123"))

    def test_a_lying_router_still_reaches_the_truncation_note(self):
        kind, said, counts = call_outcome(
            "tool_calls", "write_file", {}, 0, truncated=True
        )
        self.assertEqual(kind, "cut")
        self.assertIn("token limit", said)
        self.assertFalse(counts)


if __name__ == "__main__":
    unittest.main()
