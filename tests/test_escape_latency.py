"""Escape stops the turn now, not half a second from now."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from prompt_toolkit.keys import Keys

from yvsai.ui import theme
from yvsai.ui.screen import Screen, Transcript


class TheKeyIsDeliveredPromptly(unittest.TestCase):
    def setUp(self):
        from prompt_toolkit.application import create_app_session
        from prompt_toolkit.input import create_pipe_input
        from prompt_toolkit.output import DummyOutput

        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        pipe = self.enterContext(create_pipe_input())
        self.enterContext(create_app_session(input=pipe, output=DummyOutput()))
        self.screen = Screen(
            theme.get(theme.DEFAULT),
            str(Path(self.tmp.name) / "history"),
            Transcript(),
        )

    def test_the_escape_flush_is_not_the_half_second_default(self):
        """The number that made it feel dead."""
        self.assertLess(self.screen.app.ttimeoutlen, 0.5)

    def test_it_is_short_enough_to_feel_immediate(self):
        """Under about a tenth of a second reads as "now" to a user."""
        self.assertLessEqual(self.screen.app.ttimeoutlen, 0.1)

    def test_it_is_not_zero(self):
        """Zero would flush between the bytes of a real escape sequence, so an
        arrow key over a slow link becomes Escape followed by letters."""
        self.assertGreater(self.screen.app.ttimeoutlen, 0.0)


class TheBindingStillDecidesImmediately(unittest.TestCase):
    def setUp(self):
        from prompt_toolkit.application import create_app_session
        from prompt_toolkit.input import create_pipe_input
        from prompt_toolkit.output import DummyOutput

        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        pipe = self.enterContext(create_pipe_input())
        self.enterContext(create_app_session(input=pipe, output=DummyOutput()))
        self.screen = Screen(
            theme.get(theme.DEFAULT),
            str(Path(self.tmp.name) / "history"),
            Transcript(),
        )

    def test_the_escape_that_wins_is_eager(self):
        """prompt_toolkit runs matches[-1] and `escape enter` exists, so
        without eager the processor would hold the key waiting to see whether
        Enter followed."""
        kb = self.screen.app.key_bindings
        matches = [
            b for b in kb.get_bindings_for_keys((Keys.Escape,)) if b.filter()
        ]
        self.assertTrue(matches)
        self.assertTrue(matches[-1].eager())
