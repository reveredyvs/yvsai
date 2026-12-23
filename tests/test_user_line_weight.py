"""Your own line is told apart by its card, not by bold near-white."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.ui import render, theme  # noqa: E402
from yvsai.ui.screen import Transcript  # noqa: E402


def _rgb(h: str) -> str:
    h = h.lstrip("#")
    return ";".join(str(int(h[i : i + 2], 16)) for i in (0, 2, 4))


class HisLine(unittest.TestCase):
    def setUp(self):
        self.tr = Transcript()
        self.prev = render._width_hook, render._transcript, render._sink
        render.set_width_hook(lambda: 90)
        render.set_transcript(self.tr)
        render.set_sink(self.tr)
        render.end_batch()
        render._prev_group = None
        self.addCleanup(self.restore)

    def restore(self):
        hook, tr, sink = self.prev
        render.set_width_hook(hook)
        render.set_transcript(tr)
        render.set_sink(sink)
        render.end_batch()

    def line(self, t, text="what does the ledger say"):
        render.user_line(text, t, False)
        return next(ln for ln in self.tr.lines if text in ln)

    def test_it_is_not_bold(self):
        for light in theme.TIMES:
            t = theme.get("fool", light)
            with self.subTest(light=light):
                drawn = self.line(t, f"the ledger at {light}")
                self.assertNotIn("\x1b[1m", drawn)
                self.assertNotRegex(drawn, r"\x1b\[1;")

    def test_it_is_still_in_its_own_colour(self):
        t = theme.get("fool", "dusk")
        self.assertIn(f"38;2;{_rgb(t.user)}", self.line(t))

    def test_its_card_is_still_drawn(self):
        # What carries "this is yours" now, under any colour depth.
        t = theme.get("fool", "dusk")
        self.line(t, "one more")
        rows = [ln for ln in self.tr.lines if ln.strip()]
        at = next(i for i, ln in enumerate(rows) if "one more" in ln)
        self.assertIn("━", rows[at - 1])
        self.assertIn("─", rows[at + 1])


if __name__ == "__main__":
    unittest.main()
