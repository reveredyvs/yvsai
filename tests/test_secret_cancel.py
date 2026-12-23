"""Escape on the key prompt is a cancel, and is reported as one."""

from __future__ import annotations

import io
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.ui import theme  # noqa: E402
from yvsai.ui.screen import CANCELLED, Screen, Transcript  # noqa: E402


class EscapeIsACancel(unittest.TestCase):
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

    def test_escape_resolves_to_cancelled_not_none(self):
        from prompt_toolkit.keys import Keys

        self.screen._secret = {"label": "key for x"}
        kb = self.screen.app.key_bindings
        live = [
            b for b in kb.get_bindings_for_keys((Keys.Escape,)) if b.filter()
        ]

        class _Event:
            app = self.screen.app
            current_buffer = self.screen._secret_buf

        live[-1].call(_Event())
        self.assertIs(self.screen._secret_value, CANCELLED)
        self.assertTrue(self.screen._secret_event.is_set())

    def test_cancelled_is_falsy_and_is_not_none(self):
        self.assertFalse(CANCELLED)
        self.assertIsNotNone(CANCELLED)


class APromptSomethingElseAnswered(unittest.TestCase):
    """A sign-in's paste is offered while the browser is open, and the
    browser's callback can come first: `done` closes the prompt, leaves no
    modal on screen, and answers None."""

    setUp = EscapeIsACancel.setUp

    def test_done_closes_it(self):
        import threading
        import time

        done = threading.Event()
        threading.Timer(0.2, done.set).start()
        t0 = time.monotonic()
        self.assertIsNone(
            self.screen.ask_secret("paste", timeout=10, done=done)
        )
        self.assertLess(time.monotonic() - t0, 3)
        self.assertIsNone(self.screen._secret)

    def test_an_answer_still_wins(self):
        import threading

        done = threading.Event()

        def answer():
            self.screen._secret_value = "typed"
            self.screen._secret_event.set()

        threading.Timer(0.2, answer).start()
        self.assertEqual(
            self.screen.ask_secret("paste", timeout=10, done=done), "typed"
        )


class TheCommandsSayWhich(unittest.TestCase):
    def _out(self, fn, *a):
        from yvsai.ui import render as R

        buf = io.StringIO()
        prev = R._sink
        R.set_sink(buf)
        try:
            fn(*a)
        finally:
            R.set_sink(prev)
        return buf.getvalue()

    def _app(self, answer):
        class App:
            t = theme.get(theme.DEFAULT)
            screen = object()

            def ask_secret(self, *a, **k):
                return answer

            def activate_provider(self, p):
                pass

        return App()

    def test_provider_add_cancelled(self):
        from yvsai.commands.model import cmd_provider

        out = self._out(
            cmd_provider,
            self._app(CANCELLED),
            "add cancelp https://api.example.com/v1",
        )
        self.assertIn("key not set", out)
        self.assertNotIn("no prompt", out)
        self.assertNotIn("failed", out)

    def test_provider_add_no_prompt(self):
        from yvsai.commands.model import cmd_provider

        out = self._out(
            cmd_provider,
            self._app(None),
            "add noprompt https://api.example.com/v1",
        )
        self.assertIn("no prompt for the key", out)
        self.assertNotIn("key not set", out)
        self.assertNotIn("failed", out)


if __name__ == "__main__":
    unittest.main()
