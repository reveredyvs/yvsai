"""A running tool ticks."""

from __future__ import annotations

import re
import sys
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

_ANSI = re.compile(r"\x1b\[[0-9;]*m")


class ItMoves(unittest.TestCase):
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
        render.set_width_hook(lambda: 84)
        self.idx = self.tr.mark()
        render.tool_start("Fetch", "https://x.dev/a", self.t)

    def row(self) -> str:
        return _ANSI.sub("", self.tr.lines[self.idx])

    def mark(self) -> str:
        """The state glyph, which sits after the gutter."""
        from yvsai.ui import fog

        return self.row()[len(fog.GUTTER) : len(fog.GUTTER) + 1]

    def test_the_mark_changes_between_ticks(self):
        seen = set()
        for _ in range(4):
            self.render.pulse_live_tool()
            seen.add(self.mark())
        self.assertGreater(len(seen), 1, f"it did not move: {seen}")

    def test_it_stays_one_row(self):
        before = len(self.tr.lines)
        for _ in range(6):
            self.render.pulse_live_tool()
        self.assertEqual(len(self.tr.lines), before)

    def test_it_stays_a_fog_row(self):
        # The bug this replaced: the tick redrew in the old head
        # format, so a running row flickered between two layouts.
        from yvsai.ui import fog

        self.render.pulse_live_tool()
        self.assertTrue(self.row().startswith(fog.GUTTER), repr(self.row()))

    def test_it_still_names_the_tool(self):
        self.render.pulse_live_tool()
        self.assertIn("Fetch", self.row())

    def test_it_counts_up_once_there_is_a_number_worth_showing(self):
        # Under a second there is nothing to say and "0s" reads as
        # stopped, so the row holds "…" until the first whole second.
        self.render.pulse_live_tool()
        self.assertIn("…", self.row())
        self.render._live["t0"] = time.monotonic() - 4.2
        self.render.pulse_live_tool()
        self.assertIn("4s", self.row())

    def test_a_finished_call_stops_ticking(self):
        # The control. A row that keeps moving after its result landed
        # is worse than one that never moved.
        self.render.tool_block(
            "Fetch",
            "https://x.dev/a",
            "ok",
            self.t,
            ok=True,
            header_printed=True,
            view={
                "kind": "text",
                "summary": "200",
                "short": "200",
                "items": [],
            },
        )
        settled = self.row()
        self.render.pulse_live_tool()
        self.assertEqual(self.row(), settled)


if __name__ == "__main__":
    unittest.main()


class TheTickIsItsOwnShape(unittest.TestCase):
    def test_every_frame_is_one_cell(self):
        from rich.cells import cell_len

        from yvsai.ui import render

        for c in render._TICK:
            with self.subTest(frame=c):
                self.assertEqual(cell_len(c), 1)

    def test_no_frame_is_ambiguous_width(self):
        import unicodedata

        from yvsai.ui import render

        for c in render._TICK:
            with self.subTest(frame=c):
                self.assertNotEqual(
                    unicodedata.east_asian_width(c),
                    "A",
                    f"{c!r} shifts the whole row on some terminals",
                )

    def test_no_frame_collides_with_a_settled_mark(self):
        # The control. A tick frame equal to ⧫ or ✗ means a running row
        # is momentarily indistinguishable from a finished one.
        from yvsai.ui import render

        self.assertFalse(set(render._TICK) & set("⧫✗⟐✵"))
