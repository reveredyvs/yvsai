"""Every command's help line survives being drawn."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import yvsai.commands as C  # noqa: E402


class EveryHelpLineDraws(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        C.load()

    def test_help_runs_to_the_end(self):
        from io import StringIO

        from yvsai.ui import render
        from yvsai.ui import theme

        class Sink(StringIO):
            def isatty(self):
                return True

        sink = Sink()
        render.set_sink(sink)
        try:
            app = type("A", (), {"t": theme.get(theme.DEFAULT)})()
            C.get("help").handler(app, "")
        finally:
            render.set_sink(None)
        out = sink.getvalue()
        self.assertNotIn("failed", out, "/help did not finish")
        # The control: the last group has to be on screen
        from yvsai.ui import palette

        groups = list(palette._ORDER)
        self.assertIn(groups[-1], out, f"nothing after {groups[-1]!r}")
        for name in ("help", "skills", "resume"):
            self.assertIn(f"/{name}", out, f"/{name} is missing from /help")

    def test_a_bracket_in_a_description_is_shown_not_parsed(self):
        from io import StringIO

        from rich.console import Console

        from yvsai.ui import theme

        t = theme.get(theme.DEFAULT)
        from yvsai.ui.render import esc

        buf = StringIO()
        Console(file=buf, force_terminal=False, width=120).print(
            f"[{t.muted}]{esc('install <owner/repo[/path]>')}[/]"
        )
        self.assertIn("[/path]", buf.getvalue())


if __name__ == "__main__":
    unittest.main()


class TheListIsAPanel(unittest.TestCase):
    """Seventy-four lines of transcript to answer "what was it called"."""

    @classmethod
    def setUpClass(cls):
        C.load()

    def screen(self, cols=92):
        import tempfile

        from prompt_toolkit.application import create_app_session
        from prompt_toolkit.input import create_pipe_input
        from prompt_toolkit.output import DummyOutput

        from yvsai.ui import theme
        from yvsai.ui.screen import Screen, Transcript

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        pipe = self.enterContext(create_pipe_input())
        self.enterContext(create_app_session(input=pipe, output=DummyOutput()))
        tr = Transcript()
        sc = Screen(theme.get(theme.DEFAULT), str(Path(tmp.name) / "h"), tr)
        sc.width = lambda: cols
        self.transcript = tr
        return sc

    def run_help(self, sc):
        from yvsai.commands.system import cmd_help

        class App:
            screen = sc
            t = sc.theme
            _no_dialog = True

        cmd_help(App())
        return sc._aside

    def test_it_opens_a_panel(self):
        sc = self.screen()
        self.assertIsNotNone(self.run_help(sc))

    def test_the_transcript_never_sees_it(self):
        # The whole point. A list you opened to read is not a turn.
        sc = self.screen()
        self.run_help(sc)
        self.assertEqual(self.transcript.lines, [])

    def test_the_columns_stay_aligned(self):
        # wrap_rendered splits on " " and rejoins with one
        sc = self.screen()
        rows = [
            ln
            for ln in self.run_help(sc)["lines"]
            if ln.startswith("  /") and " " * 3 in ln
        ]
        self.assertGreater(len(rows), 20, "the list came back unaligned")
        import re

        starts = set()
        for ln in rows[:10]:
            m = re.match(r"  (\S+)\s+(\S)", ln)
            self.assertTrue(m, repr(ln))
            starts.add(m.start(2))
        self.assertEqual(len(starts), 1, f"hint column is ragged: {starts}")

    def test_nothing_overruns_the_panel(self):
        from yvsai.ui.render import visible_len

        sc = self.screen(cols=70)
        room = 70 - 2 * sc.ASIDE_INSET - 4
        for ln in self.run_help(sc)["lines"]:
            self.assertLessEqual(visible_len(ln), room, repr(ln))

    def test_it_is_taller_than_a_qq_answer(self):
        # Six rows is right for a paragraph and shows an eighth of
        # this.
        sc = self.screen()
        a = self.run_help(sc)
        self.assertGreater(a["rows"], sc.ASIDE_ROWS)
        self.assertLessEqual(sc._aside_height(), a["rows"] + 2)

    def test_it_still_prints_with_no_screen(self):
        # A child agent has no terminal and /help still has to answer.
        from io import StringIO

        from yvsai.ui import render, theme

        buf = StringIO()
        prev = render._sink
        render.set_sink(buf)
        self.addCleanup(render.set_sink, prev)

        class App:
            screen = None
            t = theme.get(theme.DEFAULT)

        from yvsai.commands.system import cmd_help

        cmd_help(App())
        self.assertIn("/compact", buf.getvalue())
