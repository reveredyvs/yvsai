"""The plan, restated at the one moment the conversation was taken away."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.core.todo import Todo  # noqa: E402


class WhatTheEchoSays(unittest.TestCase):
    def todo(self, items):
        t = Todo()
        t.write(items)
        return t

    def test_it_names_the_open_work(self):
        t = self.todo([{"text": "fix the fog rule", "state": "doing"}])
        self.assertIn("fix the fog rule", t.carry_note())

    def test_it_is_marked_as_the_program_speaking(self):
        t = self.todo([{"text": "fix the fog rule"}])
        self.assertTrue(t.carry_note().lstrip().startswith("<system_note_"))

    def test_it_says_why_it_is_being_said_now(self):
        """Without that, it is the ordinary todo reminder arriving at a strange
        moment."""
        t = self.todo([{"text": "fix the fog rule"}])
        self.assertIn("compact", t.carry_note().lower())

    def test_a_finished_item_is_not_carried(self):
        """`open_items()` has always dropped `done`, so this passes today."""
        t = self.todo(
            [
                {"text": "already shipped", "state": "done"},
                {"text": "still open", "state": "pending"},
            ]
        )
        note = t.carry_note()
        self.assertIn("still open", note)
        self.assertNotIn("already shipped", note)

    def test_a_list_with_nothing_left_says_nothing(self):
        t = self.todo([{"text": "done thing", "state": "done"}])
        self.assertEqual(t.carry_note(), "")

    def test_and_neither_does_an_empty_one(self):
        self.assertEqual(Todo().carry_note(), "")


class WhereItLands(unittest.TestCase):
    def test_the_session_appends_it_and_restarts_the_clock(self):
        from yvsai.core.session import Session

        s = Session()
        s.todo.write([{"text": "fix the fog rule", "state": "doing"}])
        s.todo.rounds_since = 9
        before = len(s.history)
        s._carry_todo()
        self.assertEqual(len(s.history), before + 1)
        self.assertIn("fix the fog rule", s.history[-1].content)
        self.assertEqual(s.history[-1].role, "user")
        self.assertEqual(s.todo.rounds_since, 0)

    def test_nothing_is_appended_when_there_is_no_plan(self):
        from yvsai.core.session import Session

        s = Session()
        before = len(s.history)
        s._carry_todo()
        self.assertEqual(len(s.history), before)

    def test_it_runs_before_the_history_is_written_to_disk(self):
        import inspect

        from yvsai.core.session import Session

        src = inspect.getsource(Session.do_compact)
        self.assertIn("_carry_todo", src)
        self.assertLess(src.index("_carry_todo"), src.index("rewrite_history"))


class ItIsNotSomewhereToGoBackTo(unittest.TestCase):
    """Excluded because it opens `[System:`."""

    def test_the_echo_adds_no_rewind_point(self):
        from yvsai.core import rewind
        from yvsai.core.session import Session

        s = Session()
        s.todo.write([{"text": "fix the fog rule"}])
        s._carry_todo()
        self.assertEqual(rewind.points(s.history), [])


if __name__ == "__main__":
    unittest.main()
