"""The in-app secret prompt."""

from __future__ import annotations

import sys
import threading
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.ui import theme  # noqa: E402
from yvsai.ui.screen import Screen, Transcript  # noqa: E402


class SecretModal(unittest.TestCase):
    def setUp(self):
        import tempfile

        from prompt_toolkit.application import create_app_session
        from prompt_toolkit.input import create_pipe_input
        from prompt_toolkit.output import DummyOutput

        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        # Otherwise prompt_toolkit warns that fd 0 is not a terminal,
        # which is true and irrelevant here
        pipe = self.enterContext(create_pipe_input())
        self.enterContext(create_app_session(input=pipe, output=DummyOutput()))
        self.screen = Screen(
            theme.get(theme.DEFAULT),
            str(Path(self.tmp.name) / "history"),
            Transcript(),
        )

    def _ask(self, label="key for deepseek"):
        """Call ask_secret from a worker, as the command path does."""
        box = {}
        th = threading.Thread(
            target=lambda: box.update(
                v=self.screen.ask_secret(label, timeout=5)
            )
        )
        th.start()
        for _ in range(100):  # wait for the modal to open
            if self.screen._secret is not None:
                break
            threading.Event().wait(0.01)
        return box, th

    def test_it_opens_a_modal_rather_than_leaving_the_screen(self):
        box, th = self._ask()
        self.assertIsNotNone(self.screen._secret)
        self.screen._resolve_secret(None)
        th.join(5)

    def test_the_typed_value_comes_back(self):
        box, th = self._ask()
        self.screen._secret_buf.text = "sk-abc123"
        self.screen._resolve_secret(self.screen._secret_buf.text)
        th.join(5)
        self.assertEqual(box["v"], "sk-abc123")

    def test_escape_cancels_and_returns_none(self):
        """Distinct from an empty answer: nothing should be stored, and the
        caller has to be able to tell the difference."""
        box, th = self._ask()
        self.screen._resolve_secret(None)
        th.join(5)
        self.assertIsNone(box["v"])

    def test_an_empty_answer_is_empty_not_cancelled(self):
        box, th = self._ask()
        self.screen._resolve_secret("")
        th.join(5)
        self.assertEqual(box["v"], "")

    def test_the_value_never_appears_in_what_is_drawn(self):
        """The whole point."""
        box, th = self._ask()
        self.screen._secret_buf.text = "sk-super-secret"
        drawn = "".join(
            text for _style, text in self.screen._secret_fragments()
        )
        self.assertIn("deepseek", drawn)
        self.assertNotIn("sk-super-secret", drawn)
        self.screen._resolve_secret(None)
        th.join(5)

    def test_the_modal_takes_focus_when_it_opens(self):
        box, th = self._ask()
        self.assertIs(
            self.screen.app.layout.current_control, self.screen._secret_control
        )
        self.screen._resolve_secret(None)
        th.join(5)

    def test_focus_goes_back_to_the_composer_afterwards(self):
        box, th = self._ask()
        self.screen._resolve_secret(None)
        th.join(5)
        self.assertIsNot(
            self.screen.app.layout.current_control, self.screen._secret_control
        )

    def test_enter_cannot_resolve_while_focus_is_elsewhere(self):
        """The failure as reported: the key was typed into the composer and
        enter answered the empty modal with it."""
        box, th = self._ask()
        self.screen.app.layout.focus(self.screen.input)
        self.screen._on_secret_enter()
        self.assertIsNotNone(
            self.screen._secret, "enter must not answer an unfocused modal"
        )
        self.assertIs(
            self.screen.app.layout.current_control, self.screen._secret_control
        )
        self.screen._resolve_secret(None)
        th.join(5)

    def test_the_buffer_is_masked(self):
        from prompt_toolkit.layout.processors import PasswordProcessor

        procs = self.screen._secret_control.input_processors or []
        self.assertTrue(
            any(isinstance(p, PasswordProcessor) for p in procs),
            "the input must render as dots, not text",
        )

    def test_the_buffer_is_cleared_after_answering(self):
        """A key left in a Buffer is a key one repaint away from the screen."""
        box, th = self._ask()
        self.screen._secret_buf.text = "sk-abc123"
        self.screen._resolve_secret(self.screen._secret_buf.text)
        th.join(5)
        self.assertEqual(self.screen._secret_buf.text, "")

    def test_it_is_not_saved_to_input_history(self):
        """The composer writes to ~/.yvsai/history."""
        box, th = self._ask()
        self.screen._secret_buf.text = "sk-abc123"
        self.screen._resolve_secret(self.screen._secret_buf.text)
        th.join(5)
        hist = Path(self.tmp.name) / "history"
        text = hist.read_text() if hist.exists() else ""
        self.assertNotIn("sk-abc123", text)

    def test_a_timeout_gives_up_rather_than_hanging_the_command(self):
        v = self.screen.ask_secret("x", timeout=0.2)
        self.assertIsNone(v)
        self.assertIsNone(self.screen._secret)


if __name__ == "__main__":
    unittest.main()
