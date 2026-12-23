"""A resumed conversation is drawn into the feed, never into a panel."""

from __future__ import annotations

import io
import unittest
from types import SimpleNamespace as NS
from unittest import mock

from yvsai import app as A
from yvsai import commands
from yvsai.ui import render, theme

commands.load()

ROWS = [f"message {i} of the conversation" for i in range(40)]


class _Screen:
    def __init__(self):
        self._aside = None
        self.panels: list[str] = []

    def show_aside(self, title, text, **_kw):
        self.panels.append(title)
        self._aside = (title, text)


class _Feed(unittest.TestCase):
    def setUp(self):
        self.out = io.StringIO()
        prev = render._sink
        render.set_sink(self.out)
        self.addCleanup(render.set_sink, prev)
        self.screen = _Screen()
        self.app = NS(
            screen=self.screen,
            t=theme.get("fool", "night"),
            settings={},
            _no_dialog=True,
        )

    def run_line(self, name: str, line: str) -> None:
        def draws(_app, _arg=""):
            for row in ROWS:
                render.console().print(row)

        cmd = commands._REGISTRY[name]
        with mock.patch.object(cmd, "handler", draws):
            A.Repl.cmd(self.app, line)

    def assertInTheFeed(self):
        self.assertEqual(self.screen.panels, [])
        text = self.out.getvalue()
        for row in (ROWS[0], ROWS[-1]):
            self.assertIn(row, text)


class AResumeIsDrawnIntoTheFeed(_Feed):
    def test_resume_with_a_session_draws_into_the_feed(self):
        self.run_line("resume", "/resume #12")
        self.assertInTheFeed()

    def test_rewind_to_a_message_draws_into_the_feed(self):
        self.run_line("rewind", "/rewind 3 msg")
        self.assertInTheFeed()

    def test_the_flag_is_on_both(self):
        self.assertTrue(commands._REGISTRY["resume"].redraws)
        self.assertTrue(commands._REGISTRY["rewind"].redraws)


class AListingIsStillAPanel(_Feed):
    """Controls: what was a listing stays one."""

    def test_bare_resume_with_no_dialog_is_a_panel(self):
        self.run_line("resume", "/resume")
        self.assertEqual(self.screen.panels, ["resume"])

    def test_another_views_argument_form_is_a_panel(self):
        self.run_line("log", "/log 50")
        self.assertEqual(self.screen.panels, ["log 50"])


if __name__ == "__main__":
    unittest.main()
