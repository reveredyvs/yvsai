"""Typing beats the spinner."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))


class TypingWins(unittest.TestCase):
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
        self.screen = Screen(
            theme.get(theme.DEFAULT), str(Path(tmp.name) / "h"), Transcript()
        )
        self.painted = 0

        def counted():
            self.painted += 1

        self.screen.app.invalidate = counted

    def test_a_spinner_tick_repaints_when_nobody_is_typing(self):
        self.screen.tick(3.0, 100)
        self.assertEqual(self.painted, 1)

    def test_a_spinner_tick_does_not_repaint_under_your_hands(self):
        self.screen.note_keystroke()
        self.screen.tick(3.0, 100)
        self.assertEqual(self.painted, 0)

    def test_the_spinner_comes_back_when_you_stop(self):
        import time

        self.screen.note_keystroke()
        self.screen._last_key -= 10.0  # ten seconds ago
        self.screen.tick(3.0, 100)
        self.assertEqual(self.painted, 1)
        del time

    def test_the_state_is_still_recorded_while_suppressed(self):
        # Suppressing the repaint must not suppress the reading, or the
        # first frame after you stop typing shows a stale elapsed.
        self.screen.note_keystroke()
        self.screen.tick(7.5, 640, word="Percolating")
        self.assertEqual(self.screen._spin_elapsed, 7.5)
        self.assertEqual(self.screen._spin_tokens, 640)

    def test_everything_else_still_repaints_immediately(self):
        # Output, a finished job, an approval. These are news, and news
        # arriving while you type is exactly when you need to see it.
        self.screen.note_keystroke()
        self.screen.invalidate()
        self.assertEqual(self.painted, 1)


if __name__ == "__main__":
    unittest.main()


class TheHookIsReallyWired(unittest.TestCase):
    """A timestamp nothing writes to is a suppression that never fires."""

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
        self.screen = Screen(
            theme.get(theme.DEFAULT), str(Path(tmp.name) / "h"), Transcript()
        )

    def test_typing_into_the_composer_records_it(self):
        before = self.screen._last_key
        self.screen.input.buffer.text = "the fog rule runs off the edge"
        self.assertGreater(self.screen._last_key, before)

    def test_and_then_the_spinner_holds_off(self):
        painted = []
        self.screen.app.invalidate = lambda: painted.append(1)
        self.screen.input.buffer.text = "still typing"
        self.screen.tick(3.0, 100)
        self.assertEqual(painted, [])
