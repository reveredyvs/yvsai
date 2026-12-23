"""The spinner waits before it appears."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.ui import theme  # noqa: E402
from yvsai.ui.screen import SPINNER_DELAY, Screen, Transcript  # noqa: E402


class ItWaitsBeforeShowing(unittest.TestCase):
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

    def tick(self, elapsed: float):
        self.screen.tick(elapsed=elapsed, tokens=0, word="thinking")

    def test_the_threshold_is_two_hundred_milliseconds(self):
        self.assertAlmostEqual(SPINNER_DELAY, 0.2)

    def test_a_fast_turn_never_shows_it(self):
        self.tick(0.05)
        self.assertEqual(self.screen.spinner_fragments(), [])
        self.tick(0.19)
        self.assertEqual(self.screen.spinner_fragments(), [])

    def test_a_slow_turn_still_shows_it(self):
        # The control. Without this, a spinner that never appears
        # passes every other test in this file.
        self.tick(0.05)
        self.tick(1.4)
        self.assertTrue(self.screen.spinner_fragments())

    def test_it_is_hidden_between_turns(self):
        self.tick(2.0)
        self.assertTrue(self.screen.spinner_fragments())
        self.screen.tick(elapsed=-1.0, tokens=0)
        self.assertEqual(self.screen.spinner_fragments(), [])

    def test_the_line_is_not_reserved_before_the_threshold(self):
        # Not just blank text: a blank line still moves the composer
        # down and back, which is the flicker being removed.
        self.tick(0.05)
        self.assertFalse(self.screen._spinner_visible())
        self.tick(0.5)
        self.assertTrue(self.screen._spinner_visible())


if __name__ == "__main__":
    unittest.main()
