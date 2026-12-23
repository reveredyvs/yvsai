"""The `⤷ ✓` line a write, an edit and an agent's call still print."""

from __future__ import annotations

import re
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

# An OSC title, an SGR, a C1 CSI and a C1 OSC, with text either side.
HOSTILE = "head \x1b]0;PWNED\x07\x1b[5;31mred\x9b2J\x9d0;title\x07 tail"
_SGR = re.compile(r"\x1b\[[0-9;]*m")


class TheResultLine(unittest.TestCase):
    COLS = 60

    def setUp(self):
        from yvsai.ui import render, theme

        self.R, self.t = render, theme.get("fool")
        saved = render._width_hook, render._transcript, render._sink
        self.addCleanup(self._restore, saved)

    def _restore(self, saved):
        hook, tr, sink = saved
        self.R.set_width_hook(hook)
        self.R.set_transcript(tr)
        self.R.set_sink(sink)
        self.R.end_batch()

    def draw(self, display: str, result: str, ok: bool = False):
        """One call drawn as `_turn` draws it, into a fresh transcript; every
        byte the transcript holds, and its rows as text."""
        from yvsai.ui.screen import Transcript

        tr = Transcript()
        self.R.set_width_hook(lambda: self.COLS)
        self.R.set_transcript(tr)
        self.R.set_sink(tr)
        self.R.end_batch()
        self.R.tool_start(display, "target", self.t)
        self.R.tool_block(
            display,
            "target",
            result,
            self.t,
            ok=ok,
            header_printed=True,
            view=None,
        )
        held = list(tr.lines)
        for blk in tr.blocks.values():
            held += list(blk.lines) + [str(blk.summary or "")]
        plain = _SGR.sub("", tr._compose())
        return "\n".join(held), [r for r in plain.splitlines() if r.strip()]

    def test_no_escape_or_control_byte_reaches_the_transcript(self):
        for display in ("Write", "Update", "Spawn", "Message", "Kill"):
            for ok in (True, False):
                with self.subTest(display=display, ok=ok):
                    raw, rows = self.draw(
                        display, HOSTILE + "\n" + "second " + HOSTILE, ok=ok
                    )
                    for bad in ("\x1b]", "\x07", "\x9b", "\x9d", "\x1b[5;31m"):
                        self.assertNotIn(bad, raw)
                    self.assertNotIn("PWNED", raw)
                    self.assertIn("head", raw)
                    self.assertIn("second head", raw)

    def test_a_wide_line_is_cut_in_cells(self):
        """Fifty CJK characters are a hundred cells."""
        from yvsai.ui.render import visible_len

        _, rows = self.draw("Write", "写" * 50, ok=True)
        line = next(r for r in rows if "写" in r)
        self.assertLessEqual(visible_len(line), self.COLS)
        self.assertTrue(line.rstrip().endswith("…"), line)

    def test_a_path_keeps_both_ends_in_cells(self):
        from yvsai.ui.render import visible_len

        path = "/srv/" + "目录/" * 30 + "chart-q3.png"
        _, rows = self.draw("Update", path, ok=True)
        line = next(r for r in rows if "目录" in r)
        self.assertLessEqual(visible_len(line), self.COLS)
        self.assertIn("…", line)
        self.assertTrue(line.rstrip().endswith("chart-q3.png"), line)
        self.assertIn("/srv/", line)


if __name__ == "__main__":
    unittest.main()
