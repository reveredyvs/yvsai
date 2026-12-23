"""A tool argument that is a sentence is cut at its tail, on a word."""

from __future__ import annotations

import re
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

_ANSI = re.compile(r"\x1b\[[0-9;]*m")

SENTENCE = (
    "Every tool row reads as words: no reprs, no key=value dumps, and no "
    "done where a real outcome exists"
)
PATH = (
    "/home/sam/yvsai-rows-rest/src/yvsai/tools/some/deep/folder/"
    "with/a/long/name/pages_tools.py"
)


class _Band(unittest.TestCase):
    def setUp(self):
        from yvsai.ui import render, theme
        from yvsai.ui.screen import Transcript

        self.render = render
        self.t = theme.get(theme.DEFAULT)
        self.tr = Transcript()
        self.cols = 80
        self.addCleanup(render.set_sink, render._sink)
        self.addCleanup(render.set_transcript, render._transcript)
        self.addCleanup(render.set_width_hook, render._width_hook)
        self.addCleanup(render.end_batch)
        self.addCleanup(render.clear_live_tool)
        render.set_sink(self.tr)
        render.set_transcript(self.tr)
        render.set_width_hook(lambda: self.cols)
        render.end_batch()

    def rows(self):
        return [
            _ANSI.sub("", ln).rstrip()
            for ln in self.tr._compose().splitlines()
            if ln.strip()
        ]

    def call(self, header, display="Goal", result="goal set"):
        view = {"kind": "text", "summary": result, "short": result}
        self.render.tool_start(display, header, self.t)
        self.render.tool_block(
            display,
            header,
            result,
            self.t,
            ok=True,
            header_printed=True,
            view=view,
        )


class AProseArgumentIsCutOnAWord(_Band):
    def arg_of(self, row):
        """The argument column of a drawn row: after the verb, before the
        result."""
        body = row.split("Goal", 1)[1] if "Goal" in row else row
        return body.strip()

    def test_the_landed_row_keeps_the_opening_and_ends_on_a_word(self):
        from yvsai.ui import fog

        self.call(fog.Prose(SENTENCE))
        row = self.rows()[0]
        self.assertIn("Every tool row reads as words", row)
        # The tail is cut, never the middle: the opening runs unbroken
        # into the ellipsis, and the ellipsis follows a whole word.
        m = re.search(r"Every tool row reads as words:([^…]*)…", row)
        self.assertIsNotNone(m, row)
        kept = "Every tool row reads as words:" + m.group(1)
        self.assertTrue(SENTENCE.startswith(kept.rstrip()), kept)
        nxt = SENTENCE[len(kept.rstrip())]
        self.assertTrue(nxt in " ,:;", f"cut mid-word before {nxt!r}: {kept}")

    def test_nothing_from_the_end_of_the_sentence_survives(self):
        from yvsai.ui import fog

        self.call(fog.Prose(SENTENCE))
        self.assertNotIn("outcome exists", self.rows()[0])

    def test_the_live_row_crops_the_same_way(self):
        from yvsai.ui import fog

        self.render.tool_start("Goal", fog.Prose(SENTENCE), self.t)
        row = self.rows()[0]
        self.assertIn("Every tool row reads as words", row)
        self.assertNotIn("outcome exists", row)

    def test_the_tick_keeps_it(self):
        from yvsai.ui import fog

        self.render.tool_start("Goal", fog.Prose(SENTENCE), self.t)
        for _ in range(3):
            self.render.pulse_live_tool()
        self.assertNotIn("outcome exists", self.rows()[0])

    def test_the_detail_rows_behind_a_batch_keep_it(self):
        from yvsai.ui import fog

        self.call(fog.Prose(SENTENCE))
        self.call(fog.Prose("A second goal, short"))
        for b in self.tr.blocks.values():
            if b.collapsed:
                self.tr.toggle(b)
        rows = self.rows()
        detail = [r for r in rows if "Every tool row" in r]
        self.assertTrue(detail, rows)
        for r in detail:
            self.assertNotIn("outcome exists", r)

    def test_the_redraw_after_a_resize_keeps_it(self):
        from yvsai.ui import fog

        self.call(fog.Prose(SENTENCE))
        self.cols = 120
        self.render.resized()
        self.tr.rebake(
            120, lambda row, cols: self.render.fog_line(row, self.t, cols)
        )
        row = self.rows()[0]
        self.assertNotIn("…no", row)
        self.cols = 70
        self.render.resized()
        self.tr.rebake(
            70, lambda row, cols: self.render.fog_line(row, self.t, cols)
        )
        row = self.rows()[0]
        self.assertIn("Every tool row", row)
        self.assertNotIn("outcome exists", row)

    def test_a_sentence_that_fits_is_drawn_whole(self):
        from yvsai.ui import fog

        self.call(fog.Prose("Ship the rows"))
        self.assertIn("Ship the rows", self.rows()[0])
        self.assertNotIn("…", self.rows()[0])


class APathStillElidesFromTheMiddle(_Band):
    """The control: everything that is not marked keeps the middle-elide,
    because the tail of a path is the part that names the file."""

    def test_a_plain_header_keeps_its_tail(self):
        self.call(PATH, display="Read", result="40 lines")
        row = self.rows()[0]
        self.assertIn("pages_tools.py", row)
        self.assertIn("…", row)


class TheSessionKeepsTheMarker(unittest.TestCase):
    """`session._header` takes the first line of what `header()` gave, and
    `splitlines()` hands back a plain `str`: the marker would be lost on the
    one path every tool row comes through."""

    def test_a_prose_header_survives_the_first_line_cut(self):
        from yvsai.core import session as S
        from yvsai.ui import fog

        got = S._first_line(fog.Prose("first line\nsecond line"))
        self.assertIsInstance(got, fog.Prose)
        self.assertEqual(got, "first line")

    def test_a_plain_header_stays_plain(self):
        from yvsai.core import session as S
        from yvsai.ui import fog

        self.assertNotIsInstance(S._first_line("ls -la\nmore"), fog.Prose)


class TheWordCut(unittest.TestCase):
    """`fog._crop_words` on its own: in cells, ends on a word, and does not
    throw most of the text away to find one."""

    def test_it_ends_on_a_word_with_an_ellipsis(self):
        from yvsai.ui import fog

        got = fog._crop_words("stay off the band for ten minutes", 20)
        self.assertTrue(got.endswith("…"), got)
        self.assertLessEqual(fog.visible_len(got), 20)
        self.assertIn(got[:-1].rstrip(), "stay off the band for ten minutes")
        self.assertEqual(got, "stay off the band…")

    def test_one_long_word_is_cut_inside_it_rather_than_emptied(self):
        from yvsai.ui import fog

        got = fog._crop_words("a" + "x" * 40, 12)
        self.assertEqual(fog.visible_len(got), 12)
        self.assertTrue(got.endswith("…"))

    def test_it_counts_cells_not_codepoints(self):
        from yvsai.ui import fog

        got = fog._crop_words("执事 执事 执事 执事 执事 执事", 11)
        self.assertLessEqual(fog.visible_len(got), 11)
        self.assertTrue(got.endswith("…"))

    def test_trailing_punctuation_does_not_sit_against_the_ellipsis(self):
        from yvsai.ui import fog

        got = fog._crop_words("first, second, third, fourth", 16)
        self.assertEqual(got, "first, second…")


if __name__ == "__main__":
    unittest.main()
