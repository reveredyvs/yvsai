"""A window too small to work in says so."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.ui import theme  # noqa: E402
from yvsai.ui.screen import MIN_COLS, MIN_ROWS, Screen, Transcript  # noqa: E402


class TheGate(unittest.TestCase):
    def setUp(self):
        from prompt_toolkit.application import create_app_session
        from prompt_toolkit.input import create_pipe_input
        from prompt_toolkit.output import DummyOutput

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        pipe = self.enterContext(create_pipe_input())
        self.enterContext(create_app_session(input=pipe, output=DummyOutput()))
        self.screen = Screen(
            theme.get(theme.DEFAULT), str(Path(tmp.name) / "h"), Transcript()
        )

    def size(self, cols, rows):
        self.screen.width = lambda: cols
        self.screen.height = lambda: rows

    def test_a_usable_window_is_not_gated(self):
        # The control: a gate that always fires hides the whole
        # program.
        self.size(100, 40)
        self.assertFalse(self.screen._too_small())

    def test_the_documented_minimum_is_usable(self):
        self.size(MIN_COLS, MIN_ROWS)
        self.assertFalse(self.screen._too_small())

    def test_one_column_short_is_gated(self):
        self.size(MIN_COLS - 1, MIN_ROWS)
        self.assertTrue(self.screen._too_small())

    def test_one_row_short_is_gated(self):
        self.size(MIN_COLS, MIN_ROWS - 1)
        self.assertTrue(self.screen._too_small())

    def test_it_says_what_is_wrong_and_what_would_fix_it(self):
        self.size(30, 8)
        text = "".join(t for _c, t in self.screen._too_small_fragments())
        self.assertIn("30", text)
        self.assertIn("8", text)
        self.assertIn(str(MIN_COLS), text)
        self.assertIn(str(MIN_ROWS), text)

    def test_the_message_fits_the_window_it_is_complaining_about(self):
        # Wrapping the "your window is too small" message is its own
        # joke.
        for cols, rows in ((20, 6), (40, 10), (58, 13)):
            self.size(cols, rows)
            for line in "".join(
                t for _c, t in self.screen._too_small_fragments()
            ).splitlines():
                with self.subTest(cols=cols):
                    self.assertLessEqual(len(line), cols)


if __name__ == "__main__":
    unittest.main()


class TheLayoutSwaps(unittest.TestCase):
    """A gate nothing consults is a predicate, not a gate."""

    def setUp(self):
        from prompt_toolkit.application import create_app_session
        from prompt_toolkit.input import create_pipe_input
        from prompt_toolkit.output import DummyOutput

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        pipe = self.enterContext(create_pipe_input())
        self.enterContext(create_app_session(input=pipe, output=DummyOutput()))
        self.screen = Screen(
            theme.get(theme.DEFAULT), str(Path(tmp.name) / "h"), Transcript()
        )

    def visible(self, cols, rows) -> set[str]:
        from prompt_toolkit.layout.containers import ConditionalContainer

        self.screen.width = lambda: cols
        self.screen.height = lambda: rows
        shown = set()
        for c in self.screen.app.layout.container.children:
            if isinstance(c, ConditionalContainer) and c.filter():
                shown.add("small" if self.screen._too_small() else "full")
        return shown

    def test_a_normal_window_shows_the_program(self):
        self.assertEqual(self.visible(100, 40), {"full"})

    def test_a_tiny_window_shows_the_apology_instead(self):
        self.assertEqual(self.visible(30, 8), {"small"})

    def test_never_both_at_once(self):
        for cols, rows in ((100, 40), (30, 8), (MIN_COLS, MIN_ROWS)):
            with self.subTest(size=(cols, rows)):
                self.assertEqual(len(self.visible(cols, rows)), 1)
