"""The approval card owns its keys while it is on screen."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.ui import theme  # noqa: E402
from yvsai.ui.screen import Screen, Transcript  # noqa: E402


class _Keys(unittest.TestCase):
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
        self.screen.width = lambda: 80

    def press(self, key):
        """Run exactly what prompt_toolkit would run for this key."""
        kb = self.screen.app.key_bindings
        matches = [b for b in kb.get_bindings_for_keys((key,)) if b.filter()]
        self.assertTrue(matches, f"nothing bound to {key!r}")

        class _Event:
            app = self.screen.app
            current_buffer = self.screen.input.buffer

        matches[-1].call(_Event())

    def card(self, command="ls -la\nline 2\nline 3\nline 4\nline 5\nline 6"):
        self.screen._appr = {"command": command, "description": "run it"}
        self.screen._appr_off = 0
        self.screen._appr_choice = None


class ArrowsReachTheCard(_Keys):
    def test_down_scrolls_the_command_with_an_empty_composer(self):
        from prompt_toolkit.keys import Keys

        self.card()
        self.assertEqual(self.screen.input.buffer.text, "")
        before = self.screen.body.vertical_scroll
        self.press(Keys.Down)
        self.assertEqual(self.screen._appr_off, 1)
        self.assertEqual(self.screen.body.vertical_scroll, before)
        self.assertIsNone(self.screen._aside, "Down must not open the jobs")

    def test_up_scrolls_the_command_back(self):
        from prompt_toolkit.keys import Keys

        self.card()
        self.screen._appr_off = 2
        self.press(Keys.Up)
        self.assertEqual(self.screen._appr_off, 1)


class LettersOnlyWithNothingTyped(_Keys):
    def test_a_letter_answers_when_the_composer_is_empty(self):
        self.card()
        self.press("o")
        self.assertEqual(self.screen._appr_choice, "once")

    def test_typing_a_word_does_not_answer(self):
        self.card()
        self.screen.input.buffer.text = "type s"  # mid-sentence, then "o"
        kb = self.screen.app.key_bindings
        live = [b for b in kb.get_bindings_for_keys(("o",)) if b.filter()]
        self.assertEqual(live, [], "o must be a letter while text is typed")
        self.assertIsNotNone(self.screen._appr, "the card must still be up")
        self.assertIsNone(self.screen._appr_choice)

    def test_the_letters_are_declared(self):
        from yvsai.ui import keymap

        rows = [
            b for b in keymap.BINDINGS if keymap.Ctx.APPROVAL in b.contexts
        ]
        keys = " ".join(b.key for b in rows)
        for letter in "osaed":
            self.assertIn(letter, keys, f"{letter} is bound and undeclared")


class QuestionMarkStaysOutOfAPassphrase(_Keys):
    def test_help_does_not_open_over_the_secret_card(self):
        self.screen._secret = {"label": "key for x"}
        self.screen._secret_buf.reset()
        kb = self.screen.app.key_bindings
        live = [b for b in kb.get_bindings_for_keys(("?",)) if b.filter()]
        if live:

            class _Event:
                app = self.screen.app
                current_buffer = self.screen._secret_buf

            live[-1].call(_Event())
        self.assertFalse(self.screen._help, "? opened help over a passphrase")


if __name__ == "__main__":
    unittest.main()
