"""A frame costs what is on screen, never what the session has cost so far."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from prompt_toolkit.formatted_text import ANSI, to_formatted_text  # noqa: E402

from yvsai.ui import screen as S  # noqa: E402
from yvsai.ui.screen import Transcript  # noqa: E402


def line(i: int) -> str:
    """A coloured row that closes its own colour, as rich writes them."""
    return f"\x1b[38;5;{i % 200 + 20}mrow {i} " + "ab cd ef gh" * 4 + "\x1b[0m"


def fill(t: Transcript, n: int, start: int = 0) -> None:
    t.write("\n".join(line(i) for i in range(start, start + n)) + "\n")


def text_of(frags) -> str:
    return "".join(f[1] for f in frags)


class WhatAFrameCosts(unittest.TestCase):
    def test_a_repaint_reads_only_the_tail(self):
        t = Transcript(max_lines=50000)
        fill(t, 3000)
        t.formatted()  # first frame bakes the prefix

        seen: list[int] = []
        real = S._parse
        S._parse = lambda s: (seen.append(len(s)), real(s))[1]
        try:
            t.write("one more line\n")
            t.formatted()
        finally:
            S._parse = real

        whole = len(t._compose())
        self.assertTrue(seen, "the frame parsed nothing at all")
        self.assertLess(
            sum(seen),
            whole // 4,
            f"a frame re-read {sum(seen)} of {whole} characters — the "
            f"prefix is not being kept",
        )

    def test_the_cost_of_a_frame_does_not_grow_with_the_session(self):
        def cost_after(n: int) -> int:
            t = Transcript(max_lines=50000)
            fill(t, n)
            t.formatted()
            seen: list[int] = []
            real = S._parse
            S._parse = lambda s: (seen.append(len(s)), real(s))[1]
            try:
                t.write("one more line\n")
                t.formatted()
            finally:
                S._parse = real
            return sum(seen)

        small, large = cost_after(1000), cost_after(20000)
        self.assertLess(
            large,
            small * 2,
            f"a frame cost {small} characters at 1000 lines and {large} at "
            f"20000 — that is the whole bug this file exists for",
        )


class ItRendersTheSameThing(unittest.TestCase):
    def test_split_parsing_equals_whole_parsing(self):
        t = Transcript(max_lines=50000)
        fill(t, 900)
        t.formatted()
        fill(t, 40, start=900)

        got = t.formatted()
        want = to_formatted_text(ANSI(t._compose()))
        self.assertEqual(text_of(got), text_of(want), "the text differs")
        # Style, per character: merging may change where the boundaries
        # are, never what any character is painted.
        gs = [f[0] for f in got for _ in f[1]]
        ws = [f[0] for f in want for _ in f[1]]
        self.assertEqual(gs, ws, "a character came out a different colour")

    def test_the_seam_lands_where_the_colour_is_closed(self):
        # A line that opens a colour and does not close it: split there
        # and the next line loses the colour it inherited.
        t = Transcript(max_lines=50000)
        for i in range(900):
            t.write(f"\x1b[31mopen {i}\n")
        t.formatted()
        t.write("tail\n")
        got, want = t.formatted(), to_formatted_text(ANSI(t._compose()))
        self.assertEqual(
            [f[0] for f in got for _ in f[1]],
            [f[0] for f in want for _ in f[1]],
        )

    def test_fragments_are_merged_not_one_per_character(self):
        t = Transcript(max_lines=50000)
        fill(t, 500)
        got = t.formatted()
        self.assertLess(
            len(got),
            len(text_of(got)) // 8,
            "the parser is still returning a fragment per character",
        )


class BlocksAboveTheTail(unittest.TestCase):
    def test_toggling_an_old_block_still_redraws_it(self):
        t = Transcript(max_lines=50000)
        fill(t, 20)
        b = t.add_block("result", ["hidden body line"], "a summary")
        b.collapsed = True
        fill(t, 2000)
        self.assertNotIn("hidden body line", t._compose())

        t.toggle(b)  # opened by hand, a thousand lines above the tail
        self.assertIn(
            "hidden body line",
            t._compose(),
            "a block opened above the baked prefix did not redraw",
        )
        self.assertIn("hidden body line", text_of(t.formatted()))

    def test_row_count_matches_the_composed_text(self):
        t = Transcript(max_lines=50000)
        fill(t, 1200)
        t.add_block("result", ["one", "two", "three"], "sum")
        fill(t, 10, start=1200)
        self.assertEqual(
            t.line_count(), t._compose().count("\n") + 1, "row count drifted"
        )


class Trimming(unittest.TestCase):
    def test_it_drops_a_chunk_rather_than_a_line(self):
        """At the cap, trimming one line per write re-bakes the whole buffer."""
        t = Transcript(max_lines=1000)
        fill(t, 1010)
        self.assertLessEqual(len(t.lines), 1000)
        before = len(t.lines)
        t.write("another\n")
        self.assertEqual(
            len(t.lines),
            before + 1,
            "it trimmed again on the very next write",
        )

    def test_the_anchors_move_with_the_lines(self):
        t = Transcript(max_lines=1000)
        fill(t, 100)
        b = t.add_block("result", ["body"], "kept summary")
        b.collapsed = False
        fill(t, 1500, start=100)
        if b.anchor in t.blocks:
            self.assertEqual(t.blocks[b.anchor], b)
            self.assertIn("body", t._compose())

    def test_clearing_forgets_the_baked_prefix(self):
        t = Transcript(max_lines=50000)
        fill(t, 2000)
        t.formatted()
        t.clear()
        t.write("fresh\n")
        self.assertEqual(text_of(t.formatted()).strip(), "fresh")


class TheCapHoldsAConversation(unittest.TestCase):
    def test_a_long_session_fits(self):
        """The cap has to clear that with room, or "the whole transcript" is a
        claim the buffer breaks at the top."""
        self.assertGreaterEqual(Transcript().max_lines, 20000)


if __name__ == "__main__":
    unittest.main()


class ThroughTheRealRenderer(unittest.TestCase):
    """The unit tests above check the fragments."""

    def setUp(self):
        import tempfile
        from prompt_toolkit.application import create_app_session
        from prompt_toolkit.input import create_pipe_input
        from prompt_toolkit.output import DummyOutput

        from yvsai.ui import theme
        from yvsai.ui.screen import Screen

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        pipe = self.enterContext(create_pipe_input())
        self.enterContext(create_app_session(input=pipe, output=DummyOutput()))
        self.t = Transcript()
        self.screen = Screen(
            theme.get(theme.DEFAULT), str(Path(tmp.name) / "h"), self.t
        )
        self.screen.width = lambda: 90
        self.screen.height = lambda: 40

    def drawn(self) -> str:
        content = self.screen.body.content.create_content(90, 40)
        rows = []
        for i in range(content.line_count):
            rows.append("".join(f[1] for f in content.get_line(i)))
        return "\n".join(rows)

    def test_a_long_transcript_draws_top_to_bottom(self):
        fill(self.t, 4000)
        out = self.drawn()
        self.assertIn("row 0 ", out, "the top of the buffer did not draw")
        self.assertIn("row 3999 ", out)

    def test_every_row_lands_where_it_was_written(self):
        """Row for row against the composed buffer, not a spot check."""
        import re as _re

        fill(self.t, 4000)
        self.t.add_block("result", ["a body line"], "a summary")
        fill(self.t, 20, start=4000)
        want = _re.sub(r"\x1b\[[0-9;]*m", "", self.t._compose())
        # A row with nothing in it is drawn as one blank cell, so the
        # pointer can land on it (`screen._with_a_cell`)
        self.assertEqual(
            [r.rstrip(" ") for r in self.drawn().split("\n")],
            [r.rstrip(" ") for r in want.split("\n")],
        )

    def test_the_row_count_the_window_sees_matches_the_buffer(self):
        fill(self.t, 4000)
        content = self.screen.body.content.create_content(90, 40)
        self.assertEqual(content.line_count, self.t.line_count())

    def test_the_cursor_cannot_point_past_the_end(self):
        # A write landing mid-render is why this clamp exists: the
        # renderer indexes the line list directly and a stale count
        # crashes it.
        fill(self.t, 500)
        self.screen._follow = True
        content = self.screen.body.content.create_content(90, 40)
        self.assertLessEqual(content.cursor_position.y, content.line_count - 1)

    def test_a_fold_still_toggles_by_row(self):
        fill(self.t, 30)
        b = self.t.add_block("result", ["the body"], "the summary")
        b.collapsed = True
        fill(self.t, 1500, start=30)
        self.assertNotIn("the body", self.drawn())
        self.t.toggle(b)
        self.assertIn("the body", self.drawn())
