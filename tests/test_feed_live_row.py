"""The call in flight is always on screen, and a fold is marked as one."""

from __future__ import annotations

import re
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.ui import render, theme  # noqa: E402
from yvsai.ui.screen import Transcript  # noqa: E402


class _Band(unittest.TestCase):
    def setUp(self):
        self.tr = Transcript()
        self.prev = render._width_hook, render._transcript, render._sink
        render.set_width_hook(lambda: 82)
        render.set_transcript(self.tr)
        render.set_sink(self.tr)
        render.end_batch()
        self.addCleanup(self.restore)
        self.t = theme.get("fool")

    def restore(self):
        hook, tr, sink = self.prev
        render.set_width_hook(hook)
        render.set_transcript(tr)
        render.set_sink(sink)
        render.end_batch()

    def screen(self) -> str:
        """What is ON screen: lines with block summaries spliced in."""
        return re.sub(r"\x1b\[[0-9;]*m", "", self.tr._compose())

    def rows(self) -> list[str]:
        return [ln for ln in self.screen().splitlines() if ln.strip()]

    def start(self, display, header):
        render.tool_start(display, header, self.t)

    def land(self, display, header, ok=True, view=None):
        render.tool_block(
            display,
            header,
            "result",
            self.t,
            ok=ok,
            elapsed="0.1s",
            header_printed=True,
            view=view
            or {"kind": "count", "summary": "40 lines", "short": "40 lines"},
        )


class TheLiveRow(_Band):
    def test_the_second_call_is_visible_while_it_runs(self):
        self.start("Read", "a.py")
        self.land("Read", "a.py")
        self.start("Read", "b.py")
        rows = self.rows()
        self.assertEqual(len(rows), 2, rows)
        self.assertIn("b.py", rows[1])
        self.assertIn("◍", rows[1])

    def test_the_live_row_folds_into_the_head_when_it_lands(self):
        self.start("Read", "a.py")
        self.land("Read", "a.py")
        self.start("Read", "b.py")
        self.land("Read", "b.py")
        rows = self.rows()
        self.assertEqual(len(rows), 1, rows)
        self.assertIn("2 calls", rows[0])

    def test_a_collapsed_head_carries_the_fold_marker(self):
        for p in ("a.py", "b.py"):
            self.start("Read", p)
            self.land("Read", p)
        self.assertIn("⋯", self.rows()[0])

    def test_a_single_call_has_no_fold_marker_in_the_count(self):
        self.start("Read", "a.py")
        self.land("Read", "a.py")
        self.assertNotIn("calls", self.rows()[0])


class AFailureUnderItsHead(_Band):
    def test_after_a_round_boundary_the_failure_names_its_command(self):
        self.start("Bash", "git log --oneline -5")
        self.land(
            "Bash",
            "git log --oneline -5",
            view={"kind": "exit", "code": 0, "summary": "exit 0"},
        )
        render.end_batch()  # what a thinking fold does between rounds
        self.start("Bash", "cat /nonexistent")
        self.land("Bash", "cat /nonexistent", ok=False, view=None)
        rows = self.rows()
        self.assertEqual(len(rows), 2, rows)
        self.assertIn("cat /nonexistent", rows[1])
        self.assertIn("✗", rows[1])
        self.assertNotIn("✗", rows[0], "the first call did not fail")


if __name__ == "__main__":
    unittest.main()
