"""The plan, pinned above the composer."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.core.todo import Todo  # noqa: E402


class TheStrip(unittest.TestCase):
    def setUp(self):
        from prompt_toolkit.application import create_app_session
        from prompt_toolkit.input import create_pipe_input
        from prompt_toolkit.output import DummyOutput

        from yvsai.ui import theme
        from yvsai.ui.screen import Screen, Transcript

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        pipe = self.enterContext(create_pipe_input())
        self.enterContext(create_app_session(input=pipe, output=DummyOutput()))
        self.todo = Todo()
        self.screen = Screen(
            theme.get(theme.DEFAULT),
            str(Path(tmp.name) / "h"),
            Transcript(),
            plan=lambda: self.todo,
        )
        self.screen.width = lambda: 80

    def plan(self) -> str:
        return "".join(t for _c, t in self.screen._plan_fragments())

    def fill(self):
        self.todo.write(
            [
                {"text": "measure every skin glyph", "state": "done"},
                {"text": "fix the context ramp", "state": "doing"},
                {"text": "route prefetch", "state": "pending"},
                {"text": "give the rest a view()", "state": "pending"},
            ]
        )

    def test_one_row_shows_what_is_being_done_now(self):
        self.fill()
        out = self.plan()
        self.assertEqual(out.count("\n"), 0, "the strip is one row")
        self.assertIn("fix the context ramp", out)
        self.assertNotIn("route prefetch", out)

    def test_it_says_how_far_along_you_are(self):
        self.fill()
        self.assertIn("4", self.plan())

    def test_an_empty_plan_takes_its_row_away(self):
        # Absence is the signal, the same rule as a healthy machine
        # showing no temperature mark. A row saying "no plan" is a row
        # spent on a non-event, forever.
        self.assertEqual(self.plan(), "")
        self.assertEqual(self.screen._plan_height(), 0)

    def test_a_finished_plan_takes_its_row_away_too(self):
        self.todo.write([{"text": "a", "state": "done"}])
        self.assertEqual(self.screen._plan_height(), 0)

    def test_a_plan_with_nothing_started_still_shows_something(self):
        # Every item pending is the state right after the model writes
        # the list, which is exactly when you most want to see it.
        self.todo.write([{"text": "first thing"}, {"text": "second"}])
        self.assertIn("first thing", self.plan())

    def test_expanding_shows_every_item(self):
        self.fill()
        self.screen._plan_open = True
        out = self.plan()
        for text in ("measure every skin glyph", "route prefetch"):
            self.assertIn(text, out)
        self.assertEqual(self.screen._plan_height(), out.count("\n") + 1)

    def test_the_expanded_list_is_bounded(self):
        self.todo.write([{"text": f"item {i}"} for i in range(20)])
        self.screen._plan_open = True
        self.assertLessEqual(self.screen._plan_height(), 10)

    def test_it_crops_and_never_wraps(self):
        from rich.cells import cell_len

        self.todo.write([{"text": "x" * 300, "state": "doing"}])
        for cols in (40, 60, 80, 120):
            self.screen.width = lambda c=cols: c
            for openness in (False, True):
                self.screen._plan_open = openness
                with self.subTest(cols=cols, open=openness):
                    for line in self.plan().splitlines():
                        self.assertLessEqual(cell_len(line), cols)

    def test_the_key_that_opens_it_is_advertised_on_it(self):
        self.fill()
        self.assertIn("^T", self.plan())


class TheKeyIsDeclared(unittest.TestCase):
    """`tests/test_keymap.py` exists because ^P sat on the status line for
    months bound to nothing."""

    def test_it_is_in_the_one_declaration(self):
        from yvsai.ui.keymap import BINDINGS

        self.assertIn("^T", [b.key for b in BINDINGS])

    def test_it_is_really_bound(self):
        # test_keymap.py walks the real binding table for every
        # declared key; this is the same assertion stated where the
        # feature lives.
        from yvsai.ui.keymap import BINDINGS

        row = next(b for b in BINDINGS if b.key == "^T")
        self.assertEqual(row.ptk, ("c-t",))


class TheTranscriptNotesTheMove(unittest.TestCase):
    def test_a_changed_plan_produces_one_line(self):
        from yvsai.core.todo import plan_moved

        before = Todo()
        before.write([{"text": "a", "state": "doing"}, {"text": "b"}])
        after = [
            {"text": "a", "state": "done"},
            {"text": "b", "state": "doing"},
        ]
        line = plan_moved(before.items, after)
        self.assertIn("b", line)
        self.assertIn("1", line)

    def test_a_rewrite_that_changed_nothing_says_nothing(self):
        # The tool sends the whole list every time, so an unchanged
        # rewrite is the common case and a line for it is pure noise.
        from yvsai.core.todo import plan_moved

        same = [{"text": "a", "state": "doing"}]
        self.assertEqual(plan_moved(same, list(same)), "")

    def test_a_first_plan_is_a_move(self):
        from yvsai.core.todo import plan_moved

        self.assertTrue(plan_moved([], [{"text": "a", "state": "doing"}]))

    def test_a_finished_plan_says_so(self):
        from yvsai.core.todo import plan_moved

        line = plan_moved(
            [{"text": "a", "state": "doing"}], [{"text": "a", "state": "done"}]
        )
        self.assertIn("done", line.lower())


if __name__ == "__main__":
    unittest.main()


class TheGoalSitsAboveThePlan(TheStrip):
    """What the project is for, over what is being done about it."""

    def goal(self, text="fix the ask modal", days=0):
        import time
        from types import SimpleNamespace

        g = SimpleNamespace(text=text, at=time.time() - days * 86400)
        self.screen._goal = lambda: g
        return g

    def test_it_draws_above_the_plan(self):
        self.goal()
        self.fill()
        out = self.plan()
        rows = out.splitlines()
        self.assertIn("fix the ask modal", rows[0])
        self.assertIn("fix the context ramp", rows[1])

    def test_no_plan_still_shows_the_goal(self):
        # They are separate things. Having no steps written down is not
        # having nothing to work towards.
        self.goal()
        self.assertIn("fix the ask modal", self.plan())
        self.assertEqual(self.screen._plan_height(), 1)

    def test_no_goal_and_no_plan_is_no_rows(self):
        self.assertEqual(self.screen._plan_height(), 0)
        self.assertEqual(self.plan(), "")

    def test_a_goal_from_today_shows_no_age(self):
        self.goal(days=0)
        self.assertNotIn("day", self.plan())

    def test_an_old_goal_wears_its_age(self):
        self.goal(days=3)
        self.assertIn("3 days", self.plan())

    def test_the_height_matches_what_it_draws(self):
        for days in (0, 3):
            for plan in (False, True):
                for openness in (False, True):
                    self.screen._goal = lambda: None
                    self.goal(days=days)
                    if plan:
                        self.fill()
                    self.screen._plan_open = openness
                    with self.subTest(days=days, plan=plan, open=openness):
                        self.assertEqual(
                            self.plan().count("\n") + 1,
                            self.screen._plan_height(),
                        )

    def test_it_crops_and_never_wraps(self):
        from rich.cells import cell_len

        self.goal(text="x" * 300, days=9)
        self.fill()
        for cols in (40, 60, 80, 120):
            self.screen.width = lambda c=cols: c
            with self.subTest(cols=cols):
                for line in self.plan().splitlines():
                    self.assertLessEqual(cell_len(line), cols)
