"""Typing while a turn is running."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.ui import theme  # noqa: E402
from yvsai.ui.screen import Screen, Transcript  # noqa: E402


class EnterAlwaysDoesSomething(unittest.TestCase):
    def setUp(self):
        from prompt_toolkit.application import create_app_session
        from prompt_toolkit.input import create_pipe_input
        from prompt_toolkit.output import DummyOutput

        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        pipe = self.enterContext(create_pipe_input())
        self.enterContext(create_app_session(input=pipe, output=DummyOutput()))
        self.sent: list[str] = []
        self.screen = Screen(
            theme.get(theme.DEFAULT),
            str(Path(self.tmp.name) / "history"),
            Transcript(),
            on_submit=self.sent.append,
        )

    def _press_enter(self, text):
        from prompt_toolkit.keys import Keys

        self.screen.input.buffer.text = text
        kb = self.screen.app.key_bindings
        matches = [
            b for b in kb.get_bindings_for_keys((Keys.ControlM,)) if b.filter()
        ]
        self.assertTrue(matches, "nothing is bound to enter")

        class _Event:
            app = self.screen.app
            current_buffer = self.screen.input.buffer

        matches[-1].call(_Event())

    def test_it_reaches_the_app_while_a_turn_is_running(self):
        self.screen.busy = True
        self._press_enter("second thought")
        self.assertEqual(self.sent, ["second thought"])

    def test_the_composer_is_cleared_either_way(self):
        self.screen.busy = True
        self._press_enter("hello")
        self.assertEqual(self.screen.input.buffer.text, "")

    def test_it_still_works_when_idle(self):
        self._press_enter("go")
        self.assertEqual(self.sent, ["go"])

    def test_an_empty_line_is_still_nothing(self):
        self.screen.busy = True
        self._press_enter("   ")
        self.assertEqual(self.sent, [])


if __name__ == "__main__":
    unittest.main()


class InterruptingGivesTheTypingBack(unittest.TestCase):
    """Esc discarded the queue outright, with a "discarded N" note."""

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

    def test_it_comes_back(self):
        self.screen.restore_input("the thing I typed")
        self.assertEqual(self.screen.input.buffer.text, "the thing I typed")

    def test_several_come_back_in_order(self):
        self.screen.restore_input("first\nsecond")
        self.assertEqual(self.screen.input.buffer.text, "first\nsecond")

    def test_it_does_not_clobber_what_is_already_there(self):
        self.screen.input.buffer.text = "already here"
        self.screen.restore_input("queued earlier")
        got = self.screen.input.buffer.text
        self.assertIn("queued earlier", got)
        self.assertIn("already here", got)

    def test_the_cursor_ends_where_you_can_type(self):
        self.screen.restore_input("text")
        self.assertEqual(
            self.screen.input.buffer.cursor_position,
            len(self.screen.input.buffer.text),
        )

    def test_restoring_nothing_changes_nothing(self):
        self.screen.input.buffer.text = "mine"
        self.screen.restore_input("")
        self.assertEqual(self.screen.input.buffer.text, "mine")


class AStopSendsTheQueue(unittest.TestCase):
    """The queue stands above the composer, ↑ takes it back unsent, and a stop
    sends it whole at the turn's end."""

    def test_the_turns_end_sends_the_queue_whatever_ended_it(self):
        src = (
            Path(__file__).resolve().parents[1] / "src" / "yvsai" / "app.py"
        ).read_text()
        body = src[src.index("    def _submit(") :]
        self.assertNotIn("if self._interrupt.is_set() and self._queued:", body)
        i = body.index("self._worker = None\n")
        self.assertIn("self._queue_next()", body[i : i + 300])

    def test_nothing_queued_is_dropped_on_the_way(self):
        from types import SimpleNamespace as NS

        from yvsai.app import Repl

        app = NS(_queued=["a", "b", "/compact", "c"])
        sent = []
        while (nxt := Repl._queue_next(app)) is not None:
            sent.append(nxt)
        self.assertEqual(sent, ["a\nb", "/compact", "c"])
