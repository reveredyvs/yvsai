"""A call that worked and has nothing to say leaves its result empty."""

from __future__ import annotations

import re
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))


class TheResultColumn(unittest.TestCase):
    def setUp(self):
        from yvsai.ui import render, theme
        from yvsai.ui.screen import Transcript

        self.render = render
        self.t = theme.get(theme.DEFAULT)
        self.tr = Transcript()
        self.addCleanup(render.set_sink, render._sink)
        self.addCleanup(render.set_transcript, render._transcript)
        self.addCleanup(render.set_width_hook, render._width_hook)
        self.addCleanup(render.end_batch)
        render.set_sink(self.tr)
        render.set_transcript(self.tr)
        render.set_width_hook(lambda: 100)
        render.end_batch()

    def row(self, ok=True, denied=False, view=None):
        self.render.tool_start("Agents", "", self.t)
        self.render.tool_block(
            "Agents",
            "",
            "3 in /home/sam/yvsai",
            self.t,
            ok=ok,
            denied=denied,
            header_printed=True,
            view=view,
        )
        rows = [
            re.sub(r"\x1b\[[0-9;]*m", "", ln).rstrip()
            for ln in self.tr._compose().splitlines()
            if ln.strip()
        ]
        return rows[0]

    def test_a_success_with_no_view_says_nothing(self):
        row = self.row()
        self.assertNotIn("done", row)
        self.assertTrue(row.endswith("Agents"), repr(row))

    def test_a_view_with_no_summary_says_nothing_either(self):
        row = self.row(view={"kind": "text", "summary": ""})
        self.assertNotIn("done", row)

    def test_a_failure_still_says_failed(self):
        self.assertIn("failed", self.row(ok=False))

    def test_a_denial_still_says_denied(self):
        row = self.row(ok=False, denied=True)
        self.assertIn("denied", row)
        self.assertNotIn("failed", row)

    def test_the_mark_still_says_it_worked(self):
        # NO_COLOR: with the word gone, the shape carries the outcome.
        self.assertIn("⧫", self.row())


if __name__ == "__main__":
    unittest.main()
