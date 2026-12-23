"""The veil: where the conversation stops being in context."""

from __future__ import annotations

import io
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from rich.console import Console  # noqa: E402

from yvsai.ui import render, theme  # noqa: E402


def paint(cols: int, **kw) -> str:
    buf = io.StringIO()
    prev_console, prev_hook = render.console(), render._width_hook
    render._console = Console(file=buf, width=cols, force_terminal=False)
    render.set_width_hook(lambda: cols + 2)
    try:
        render.veil(theme.get("fool"), **kw)
    finally:
        render._console = prev_console
        render.set_width_hook(prev_hook)
    return buf.getvalue()


class TheRule(unittest.TestCase):
    def test_it_says_what_was_lost(self):
        out = paint(100, turns=14, before=31000, after=4000)
        self.assertIn("14", out)
        self.assertIn("veil", out.lower())

    def test_it_reports_tokens_in_a_readable_unit(self):
        # "27000" is a number to convert before it means anything, and
        # the transcript is not where anyone is going to.
        out = paint(100, turns=14, before=31000, after=4000)
        self.assertIn("27k", out)

    def test_one_turn_is_not_pluralised(self):
        self.assertIn("1 turn ", paint(100, turns=1, before=900, after=100))

    def test_it_fits_the_terminal(self):
        for cols in (40, 60, 80, 120, 200):
            for line in paint(
                cols, turns=14, before=31000, after=4000
            ).splitlines():
                with self.subTest(cols=cols):
                    self.assertLessEqual(len(line), cols)

    def test_it_fills_the_width(self):
        # A rule that stops short reads as a stray line of punctuation
        # rather than as a boundary across the conversation.
        for cols in (60, 100):
            longest = max(
                len(l)
                for l in paint(
                    cols, turns=14, before=31000, after=4000
                ).splitlines()
                if l.strip()
            )
            with self.subTest(cols=cols):
                self.assertGreaterEqual(longest, cols - 4)

    def test_it_survives_without_colour(self):
        # The marker has to be in the characters, not in the styling:
        # under NO_COLOR a coloured rule is an unexplained line of
        # dashes.
        out = paint(80, turns=3, before=9000, after=1000)
        self.assertNotIn("\x1b", out)
        self.assertIn("veil", out.lower())

    def test_a_narrow_terminal_still_names_the_boundary(self):
        out = paint(40, turns=14, before=31000, after=4000)
        self.assertIn("veil", out.lower())


if __name__ == "__main__":
    unittest.main()


class CompactionDrawsIt(unittest.TestCase):
    """A rule nothing calls is decoration."""

    def test_the_compaction_report_draws_the_boundary(self):
        import yvsai.app as app_mod

        drawn = []
        real = render.veil
        render.veil = lambda t, **kw: drawn.append(kw)
        self.addCleanup(setattr, render, "veil", real)

        app_mod.report_compaction(
            theme.get("fool"),
            {
                "summarised": 14,
                "before": 31000,
                "after": 4000,
                "saved_pct": 87,
            },
        )
        self.assertEqual(len(drawn), 1, "compaction drew no boundary")
        self.assertEqual(drawn[0]["turns"], 14)
        self.assertEqual(drawn[0]["before"], 31000)
        self.assertEqual(drawn[0]["after"], 4000)

    def test_it_says_how_much_reasoning_was_folded(self):
        # The one thing compaction drops by design.
        import yvsai.app as app_mod

        lines = []
        real_ok, real_veil = render.ok, render.veil
        render.ok = lambda msg, t: lines.append(msg)
        render.veil = lambda t, **kw: None
        self.addCleanup(setattr, render, "ok", real_ok)
        self.addCleanup(setattr, render, "veil", real_veil)

        app_mod.report_compaction(
            theme.get("fool"),
            {
                "summarised": 14,
                "before": 31000,
                "after": 4000,
                "saved_pct": 87,
                "dropped_thoughts": 9,
            },
        )
        self.assertTrue(any("9" in ln and "thought" in ln for ln in lines))

    def test_no_folded_reasoning_is_not_mentioned(self):
        # Absence is the signal: a run that folded no thought says
        # nothing about thoughts.
        import yvsai.app as app_mod

        lines = []
        real_ok, real_veil = render.ok, render.veil
        render.ok = lambda msg, t: lines.append(msg)
        render.veil = lambda t, **kw: None
        self.addCleanup(setattr, render, "ok", real_ok)
        self.addCleanup(setattr, render, "veil", real_veil)

        app_mod.report_compaction(
            theme.get("fool"),
            {
                "summarised": 14,
                "before": 31000,
                "after": 4000,
                "saved_pct": 87,
                "dropped_thoughts": 0,
            },
        )
        self.assertFalse(any("thought" in ln for ln in lines))

    def test_it_reports_nothing_when_nothing_was_compacted(self):
        # A rule across the transcript for a no-op is a lie about what
        # the model can see.
        import yvsai.app as app_mod

        drawn = []
        real = render.veil
        render.veil = lambda t, **kw: drawn.append(kw)
        self.addCleanup(setattr, render, "veil", real)

        app_mod.report_compaction(
            theme.get("fool"),
            {"summarised": 0, "before": 100, "after": 100, "saved_pct": 0},
        )
        self.assertEqual(drawn, [])
