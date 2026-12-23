"""The one switch a `-p` run sets, and the terminal-only paths that ask it."""

from __future__ import annotations

import io
import os
import unittest
from unittest import mock

from yvsai import app as app_mod


def _repl(on: bool):
    from yvsai.ui import theme

    r = object.__new__(app_mod.Repl)
    r.theme = theme.get(theme.DEFAULT)
    r._print_run = on
    r.screen = None
    r.settings = {}
    r._hooks = dict(app_mod.hooks.DEFAULT_HOOKS)
    r._can_play = False
    return r


class NoHookFires(unittest.TestCase):
    """hooks.json is the terminal's: a `turn_end` script run from a git hook's
    `-p` is noise, and an `ask_user` card still rings `ask`."""

    def fired(self, on):
        with mock.patch.object(app_mod.hooks, "fire") as fire:
            _repl(on)._hook("ask", count=1)
        return fire.called

    def test_off_in_a_print_run(self):
        self.assertFalse(self.fired(True))

    def test_the_control_a_terminal_fires(self):
        self.assertTrue(self.fired(False))

    def test_approval_still_fires(self):
        """A policy hook may refuse an act and never permit one, so it stays
        on: a -p run answers every card as nobody asked, and the script's
        reason is the better sentence for the model to read."""
        with mock.patch.object(
            app_mod.hooks, "fire", return_value="policy says no"
        ) as fire:
            why = _repl(True)._hook("approval", command="rm -rf x")
        self.assertTrue(fire.called)
        self.assertEqual(why, "policy says no")


class ASecretPromptReadsNothing(unittest.TestCase):
    """With no screen the secret door reads the terminal; in `-p` stdin may be
    the pipe, and the piped text would be taken as a password."""

    def test_nobody_is_there(self):
        piped = io.StringIO("hunter2\n")
        with (
            mock.patch("sys.stdin", piped),
            mock.patch.object(app_mod.prov, "prompt_secret") as asked,
            mock.patch.object(app_mod.render, "warn") as said,
        ):
            got = _repl(True).ask_secret("key> ", "the key")
        self.assertIsNone(got)
        self.assertIn("nobody", said.call_args[0][0])
        asked.assert_not_called()
        self.assertEqual(piped.read(), "hunter2\n")

    def test_the_control_a_terminal_asks(self):
        with mock.patch.object(
            app_mod.prov, "prompt_secret", return_value="k"
        ) as asked:
            got = _repl(False).ask_secret("key> ", "the key")
        self.assertEqual(got, "k")
        asked.assert_called_once()


class NoInitOffer(unittest.TestCase):
    """The note asks the model to offer `/init`, a command typed at a terminal;
    offered in a `-p` answer it is a line in somebody's pipe."""

    def note_sent(self, on):
        from yvsai.core import projectdoc

        r = _repl(on)
        r._nudged_projectdoc_missing = False
        with mock.patch.object(
            projectdoc, "missing_note", return_value="OFFER-INIT"
        ):
            return r._missing_doc_note() == "OFFER-INIT"

    def test_off_in_a_print_run(self):
        self.assertFalse(self.note_sent(True))

    def test_the_control_a_terminal_is_offered(self):
        self.assertTrue(self.note_sent(False))


if __name__ == "__main__":
    os.environ.setdefault("YVSAI_HOME", "/tmp/yvsai-test-home")
    unittest.main()
