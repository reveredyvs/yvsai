"""What the user could not see: the fence, the peers, the pad, the dream."""

from __future__ import annotations

import io
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace as NS

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai import app as A  # noqa: E402
from yvsai import commands  # noqa: E402
from yvsai.ui import render, theme  # noqa: E402

commands.load()


class _Screen:
    def __init__(self):
        self.panels: list[tuple[str, str]] = []
        self._aside = None

    def show_aside(self, title, text, **kw):
        self.panels.append((title, text))
        self._aside = {"title": title}


class _Dispatch(unittest.TestCase):
    def setUp(self):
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
            settings={"sandbox": "off"},
            _scope="test-scope",
        )
        base.update(kw)
        return NS(**base)


class TheBannerSaysSo(unittest.TestCase):
    def test_the_fence_line_names_the_mode(self):
        from yvsai.ui import banner

        app = NS(settings={"sandbox": "off"})
        self.assertIn("off", banner.fence_line(app))
        app = NS(settings={"sandbox": "strict", "sandbox_write": "~/.cache"})
        line = banner.fence_line(app)
        self.assertIn("strict", line)

    def test_the_peers_line_names_who_else_is_here(self):
        from yvsai.core import roster
        from yvsai.ui import banner

        rows = [
            roster.Row(name="alpha-polaris", pid=1, title="me"),
            roster.Row(name="bravo-vega", pid=2, title="the other one"),
        ]
        self.addCleanup(setattr, roster, "live", roster.live)
        self.addCleanup(setattr, roster, "is_mine", roster.is_mine)
        roster.live = lambda cwd: rows
        roster.is_mine = lambda row, me="": row.name == "alpha-polaris"
        line = banner.peers_line()
        self.assertIn("bravo-vega", line)
        self.assertNotIn("alpha-polaris", line)

    def test_alone_says_alone(self):
        from yvsai.core import roster
        from yvsai.ui import banner

        self.addCleanup(setattr, roster, "live", roster.live)
        roster.live = lambda cwd: []
        self.assertIn("alone", banner.peers_line())


class ConfigCarriesTheFence(_Dispatch):
    def test_the_permissions_tab_names_the_sandbox(self):
        from yvsai.commands.config import _config_tabs

        tabs = _config_tabs(
            self.app(
                settings={
                    "sandbox": "strict",
                    "sandbox_write": "~/.cache",
                    "trust_read_only": False,
                    "approve_reads": False,
                    "permission_mode": "yolo",
                }
            )
        )
        text = "\n".join(
            "\n".join(t.get("lines", []))
            if isinstance(t, dict)
            else "\n".join(t[1])
            for t in tabs
        )
        self.assertIn("sandbox", text)
        self.assertIn("strict", text)


class PeersCommand(_Dispatch):
    def test_peers_lists_the_others_in_a_panel(self):
        from yvsai.core import roster

        rows = [
            roster.Row(name="alpha-polaris", pid=1, title="me"),
            roster.Row(
                name="bravo-vega",
                pid=2,
                title="editing theme.py",
                goal="skins",
            ),
        ]
        self.addCleanup(setattr, roster, "live", roster.live)
        self.addCleanup(setattr, roster, "is_mine", roster.is_mine)
        roster.live = lambda cwd: rows
        roster.is_mine = lambda row, me="": row.name == "alpha-polaris"
        A.Repl.cmd(self.app(), "/peers")
        text = self.screen.panels[0][1] if self.screen.panels else self.out()
        self.assertIn("bravo-vega", text)
        self.assertIn("editing theme.py", text)

    def test_alone_is_a_receipt(self):
        from yvsai.core import roster

        self.addCleanup(setattr, roster, "live", roster.live)
        roster.live = lambda cwd: []
        A.Repl.cmd(self.app(), "/peers")
        self.assertEqual(self.screen.panels, [])
        self.assertIn("nobody else", self.out())


class ScratchCommand(_Dispatch):
    def test_scratch_shows_the_pad(self):
        from yvsai.tools import scratch

        self.addCleanup(setattr, scratch, "_read", scratch._read)
        scratch._read = lambda: "line one\nline two\nline three\nline four"
        A.Repl.cmd(self.app(), "/scratch")
        self.assertTrue(self.screen.panels)
        self.assertIn("line three", self.screen.panels[0][1])

    def test_an_empty_pad_is_a_receipt(self):
        from yvsai.tools import scratch

        self.addCleanup(setattr, scratch, "_read", scratch._read)
        scratch._read = lambda: ""
        A.Repl.cmd(self.app(), "/scratch")
        self.assertIn("empty", self.out())


class DreamStatus(_Dispatch):
    def test_status_says_when_and_whether_due(self):
        from yvsai.core.dream import state

        self.addCleanup(setattr, state, "load", state.load)
        state.load = lambda scope: {
            "last_run": 1_700_000_000.0,
            "retry_after": 0.0,
            "caught_up": True,
        }
        A.Repl.cmd(self.app(pages_mem=object()), "/dream status")
        out = self.out() + "".join(t for _n, t in self.screen.panels)
        self.assertIn("last pass", out)
        self.assertIn("owed here", out)
        self.assertIn("due now", out)


if __name__ == "__main__":
    unittest.main()
