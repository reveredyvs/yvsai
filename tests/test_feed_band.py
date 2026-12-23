"""A turn's work is one band: no blank rows between thinking and tools."""

from __future__ import annotations

import io
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))


class _Sink(unittest.TestCase):
    def setUp(self):
        from yvsai.ui import render, theme

        self.render = render
        self.t = theme.get("fool")
        self.buf = io.StringIO()
        self.addCleanup(render.set_sink, render._sink)
        self.addCleanup(render.set_width_hook, render._width_hook)
        render.set_sink(self.buf)
        render.set_width_hook(lambda: 80)
        render._prev_group = None

    def blanks(self) -> int:
        return self.buf.getvalue().count("\n")


class NoGapInsideTheBand(_Sink):
    def test_thinking_then_trail_is_flush(self):
        g = self.render.group
        g("user")
        g("thinking")
        g("trail")
        self.assertEqual(self.blanks(), 0)

    def test_trail_then_thinking_is_flush(self):
        g = self.render.group
        g("user")
        g("trail")
        g("thinking")
        g("trail")
        self.assertEqual(self.blanks(), 0)

    def test_the_answer_still_opens_a_gap(self):
        g = self.render.group
        g("user")
        g("trail")
        g("answer")
        self.assertEqual(self.blanks(), 1)


class TheThinkingRow(_Sink):
    def test_it_carries_the_first_sentence_and_the_duration(self):
        row = self.render.think_row(
            ["Let me look at the registry first. Then the tests.", "more"],
            4.2,
            self.t,
            self.render.width(),
        )
        import re

        plain = re.sub(r"\x1b\[[0-9;]*m", "", row)
        self.assertIn("✵", plain)
        self.assertIn("Let me look at the registry first", plain)
        self.assertIn("4.2s", plain)
        self.assertIn("⋯", plain)
        self.assertNotIn("tok", plain)
        self.assertTrue(plain.startswith("  ┆ "), plain)

    def test_it_never_exceeds_the_width(self):
        from yvsai.ui.render import visible_len

        w = self.render.width()
        row = self.render.think_row(["x" * 500], 4.2, self.t, w)
        self.assertLessEqual(visible_len(row), w)


if __name__ == "__main__":
    unittest.main()
