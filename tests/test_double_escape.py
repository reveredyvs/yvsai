"""Escape twice, on an empty composer, opens the rewind picker."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from prompt_toolkit.keys import Keys

from yvsai.ui import screen as screen_mod
from yvsai.ui import theme
from yvsai.ui.screen import Screen, Transcript


class _Keys(unittest.TestCase):
    def setUp(self):
        from prompt_toolkit.application import create_app_session
        from prompt_toolkit.input import create_pipe_input
        from prompt_toolkit.output import DummyOutput

        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        pipe = self.enterContext(create_pipe_input())
        self.enterContext(create_app_session(input=pipe, output=DummyOutput()))
        self.stopped = []
        self.screen = Screen(
            theme.get(theme.DEFAULT),
            str(Path(self.tmp.name) / "history"),
            Transcript(),
            on_interrupt=lambda: self.stopped.append(1),
        )
        self.screen.rewind_rows = lambda: [
            {"n": 1, "when": "21:12", "text": "the first", "files": 0}
        ]

    def esc(self):
        kb = self.screen.app.key_bindings
        matches = [
            b for b in kb.get_bindings_for_keys((Keys.Escape,)) if b.filter()
        ]
        screen = self.screen

        class _Event:
            app = screen.app
            current_buffer = screen.input.buffer

        matches[-1].call(_Event())

    def buffer(self):
        return self.screen.input.buffer.text

    def picker(self) -> bool:
        dlg = self.screen.dialog
        return dlg.is_open and dlg.spec.title == "Rewind"


class StoppingTheTurnIsUnaffected(_Keys):
    """The path that must not get slower or stranger."""

    def test_one_press_stops_a_running_turn(self):
        self.screen.set_busy(True)
        self.esc()
        self.assertEqual(len(self.stopped), 1)

    def test_it_does_not_wait_for_a_second_press(self):
        """Detecting a double-tap by waiting would put the delay back that
        ttimeoutlen was just taken out for."""
        self.screen.set_busy(True)
        self.esc()
        self.assertEqual(len(self.stopped), 1)
        self.assertEqual(self.buffer(), "")

    def test_two_presses_while_busy_do_not_open_the_list(self):
        """Stopping twice is stopping twice."""
        self.screen.set_busy(True)
        self.esc()
        self.esc()
        self.assertFalse(self.picker())


class OnAnIdleEmptyComposer(_Keys):
    def test_one_press_does_nothing(self):
        self.esc()
        self.assertEqual(self.buffer(), "")

    def test_two_presses_open_the_rewind_picker(self):
        self.esc()
        self.esc()
        self.assertTrue(self.picker())

    def test_and_the_composer_is_left_as_it_was(self):
        """A panel, not a line in the composer: nothing is written into the box
        you type in."""
        self.esc()
        self.esc()
        self.assertEqual(self.buffer(), "")
        self.assertFalse(self.screen._palette_open())

    def test_two_slow_presses_do_not_count(self):
        """A press now and a press a minute later are two separate presses that
        each meant nothing."""
        self.esc()
        self.screen._esc_at -= screen_mod.DOUBLE_ESC + 1
        self.esc()
        self.assertFalse(self.picker())

    def test_a_third_press_after_it_opened_closes_the_picker(self):
        self.esc()
        self.esc()
        self.esc()
        self.assertFalse(self.screen.dialog.is_open)
        self.assertEqual(self.stopped, [])


class WithSomethingTyped(_Keys):
    def test_it_leaves_what_you_wrote_alone(self):
        self.screen.input.buffer.text = "half a question"
        self.esc()
        self.esc()
        self.assertEqual(self.buffer(), "half a question")
        self.assertFalse(self.picker())


class WithAModalUp(_Keys):
    def test_escape_answers_the_modal_rather_than_rewinding(self):
        """The dispatcher's order: answer what is in front of you first."""
        got = []
        self.screen._appr = {"title": "run this?", "resolve": got.append}
        self.screen._resolve_approval = got.append
        self.esc()
        self.esc()
        self.assertFalse(self.picker())
