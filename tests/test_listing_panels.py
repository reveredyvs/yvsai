"""A listing is a panel, whatever command produced it."""

from __future__ import annotations

import io
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace as NS

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai import app as A  # noqa: E402
from yvsai import commands  # noqa: E402
from yvsai.ui import theme  # noqa: E402

commands.load()


class _Screen:
    def __init__(self):
        self.panels: list[tuple[str, str]] = []
        self._aside = None

    def show_aside(self, title, text, **kw):
        self.panels.append((title, text))
        self._aside = {"title": title}

    def ask_approval(self, *a, **k):
        return "once"


class _Dispatch(unittest.TestCase):
    def setUp(self):
        from yvsai.ui import render

        self.buf = io.StringIO()
        self.addCleanup(render.set_sink, render._sink)
        render.set_sink(self.buf)
        self.screen = _Screen()

    def out(self):
        import re

        return re.sub(r"\x1b\[[0-9;]*m", "", self.buf.getvalue())

    def app(self, **kw):
        base = dict(
            t=theme.get("fool"),
            screen=self.screen,
            settings={"permission_mode": "yolo", "think": "off"},
            theme=theme.get("fool"),
            _scope="test-scope",
        )
        base.update(kw)
        return NS(**base)


class ListingsBecomePanels(_Dispatch):
    def test_skin_list_is_a_panel(self):
        A.Repl.cmd(self.app(), "/skin")
        self.assertEqual(len(self.screen.panels), 1)
        title, text = self.screen.panels[0]
        self.assertIn("moon", text)
        self.assertNotIn("moon", self.out(), "it also printed the list")

    def test_a_short_status_still_prints(self):

        app = self.app()
        A.Repl.cmd(app, "/mode")
        self.assertEqual(self.screen.panels, [])
        self.assertIn("mode:", self.out())

    def test_a_handler_that_opens_its_own_panel_is_left_alone(self):
        A.Repl.cmd(self.app(), "/help")
        self.assertEqual(len(self.screen.panels), 1)
        self.assertEqual(self.screen.panels[0][0], "commands")

    def test_a_listing_verb_is_a_panel_too(self):
        A.Repl.cmd(self.app(), "/soul show")
        self.assertEqual(len(self.screen.panels), 1)
        self.assertIn("soul", self.screen.panels[0][0])


class HelpUsesTheWorlds(unittest.TestCase):
    def test_help_groups_by_the_palette_worlds(self):
        from yvsai.commands.system import _help_lines

        lines = _help_lines(100)
        heads = [ln for ln in lines if ln and not ln.startswith(" ")]
        self.assertIn("the record", heads)
        self.assertIn("the vessel", heads)
        self.assertNotIn("session", heads)


if __name__ == "__main__":
    unittest.main()
