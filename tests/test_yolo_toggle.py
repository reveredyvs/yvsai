"""Shift+Tab flips yolo from the composer."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai import commands  # noqa: E402
from yvsai.tools import permissions  # noqa: E402
from yvsai.ui import theme  # noqa: E402
from yvsai.ui.screen import Screen, Transcript  # noqa: E402


class ToggleIsACommand(unittest.TestCase):
    """`/yolo toggle` flips, and is typeable like anything else."""

    class FakeApp:
        def __init__(self):
            self.theme = theme.get("fool")
            # /yolo writes the mode down now.
            self.settings = {}

        @property
        def t(self):
            return self.theme

    def setUp(self):
        commands.load()
        self.app = self.FakeApp()
        prev = permissions.approvals.session_yolo
        self.addCleanup(setattr, permissions.approvals, "session_yolo", prev)
        prev_mode = permissions.approvals.session_mode
        self.addCleanup(
            setattr, permissions.approvals, "session_mode", prev_mode
        )
        permissions.approvals.session_yolo = False

    def run_yolo(self, arg):
        commands.get("yolo").handler(self.app, arg)

    def test_toggle_turns_it_on_from_off(self):
        self.run_yolo("toggle")
        self.assertTrue(permissions.approvals.session_yolo)

    def test_toggle_turns_it_off_from_on(self):
        permissions.approvals.session_yolo = True
        self.run_yolo("toggle")
        self.assertFalse(permissions.approvals.session_yolo)

    def test_it_is_written_down(self):
        """Nothing called the command with an argument, so nothing noticed."""
        self.run_yolo("on")
        self.assertEqual(self.app.settings["permission_mode"], "yolo")

    def test_the_mode_moves_with_the_flag(self):
        self.run_yolo("on")
        self.assertEqual(permissions.approvals.session_mode, "yolo")
        self.run_yolo("off")
        self.assertEqual(permissions.approvals.session_mode, "manual")

    def test_on_and_off_still_mean_what_they_said(self):
        # Toggle is an addition, not a replacement
        self.run_yolo("on")
        self.assertTrue(permissions.approvals.session_yolo)
        self.run_yolo("off")
        self.assertFalse(permissions.approvals.session_yolo)
        self.run_yolo("off")
        self.assertFalse(permissions.approvals.session_yolo)


class ShiftTabFromTheComposer(unittest.TestCase):
    def setUp(self):
        from prompt_toolkit.application import create_app_session
        from prompt_toolkit.input import create_pipe_input
        from prompt_toolkit.output import DummyOutput

        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        pipe = self.enterContext(create_pipe_input())
        self.enterContext(create_app_session(input=pipe, output=DummyOutput()))
        self.submitted: list[str] = []
        self.cycled: list[int] = []
        self.screen = Screen(
            theme.get(theme.DEFAULT),
            str(Path(self.tmp.name) / "history"),
            Transcript(),
            on_submit=self.submitted.append,
        )
        self.screen.on_mode_cycle = lambda: self.cycled.append(1)

    def _press_shift_tab(self):
        from prompt_toolkit.keys import Keys

        kb = self.screen.app.key_bindings
        matches = [
            b for b in kb.get_bindings_for_keys((Keys.BackTab,)) if b.filter()
        ]
        if not matches:
            return None
        screen = self.screen

        class _Event:
            app = screen.app
            current_buffer = screen.input.buffer

        matches[-1].call(_Event())
        return True

    def test_it_cycles_the_mode(self):
        self._press_shift_tab()
        self.assertEqual(len(self.cycled), 1)

    def test_it_does_not_submit_a_turn(self):
        """The change."""
        self._press_shift_tab()
        self.assertEqual(self.submitted, [])

    def test_it_leaves_what_you_were_typing_alone(self):
        # A half-written message must survive: the toggle is a side
        # errand, not a submit of the composer.
        self.screen.input.buffer.text = "explain the fog rule"
        self._press_shift_tab()
        self.assertEqual(len(self.cycled), 1)
        self.assertEqual(self.screen.input.buffer.text, "explain the fog rule")

    def test_it_does_nothing_while_an_approval_is_up(self):
        # Answering "may I run this?" with a key that silences the
        # question entirely is the one place this must not fire.
        self.screen._appr = {"command": "rm -rf /", "description": "d"}
        self._press_shift_tab()
        self.assertEqual(self.submitted, [])

    def test_it_does_nothing_while_a_secret_is_being_asked(self):
        self.screen._secret = {"label": "api key"}
        self._press_shift_tab()
        self.assertEqual(self.submitted, [])


if __name__ == "__main__":
    unittest.main()
