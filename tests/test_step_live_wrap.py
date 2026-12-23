"""A live step's description is never cut short."""

from __future__ import annotations

import re
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.ui import fog, render, steps, theme  # noqa: E402

# 129 cells: one row at none of the three widths, two at 80 and 120, more than
# two at 60.
LONG = (
    "Reading the project layout and the settings loader to find where "
    "the saved values are coerced on load and which defaults it drops"
)
SHORT = "Reading the notes"


def _plain(s: str) -> str:
    return re.sub(r"\x1b\[[0-9;]*m", "", s)


class _Head(unittest.TestCase):
    def setUp(self):
        self.t = theme.get("fool")

    def rows(self, doing, cols, secs=4.0, **kw):
        row = steps.StepRow(
            live=True,
            doing=doing,
            current="Read src/yvsai/store/settings.py",
            counts={"read": 2},
            secs=secs,
            **kw,
        )
        # At `cols`, as the screen draws it: the console outside one is
        # 80 wide and crops.
        with render.drawing_at(cols):
            return _plain(row.line(self.t, cols)).split("\n")


class ADescriptionWraps(_Head):
    def check(self, cols):
        rows = self.rows(LONG, cols)
        for r in rows:
            self.assertEqual(render.visible_len(r), cols, repr(r))
        text = len(fog.GUTTER) + 2
        # The clock is on the first row, at its end.
        self.assertTrue(rows[0].rstrip().endswith("4s"), rows[0])
        if render.visible_len(LONG) + 2 + 2 <= cols - text:
            self.assertEqual(len(rows), 2, rows)
            self.assertIn(LONG, rows[0])
            self.assertIn("↳", rows[1])
            return
        self.assertEqual(len(rows), 3, rows)
        # The second row is under the first's text, and only text.
        self.assertEqual(rows[1][:text].strip(" ┆"), "", rows[1])
        self.assertNotEqual(rows[1][text], " ", rows[1])
        self.assertNotIn("4s", rows[1])
        self.assertIn("↳", rows[2])
        said = (rows[0][text:].rsplit("4s", 1)[0].strip() + " ") + rows[1][
            text:
        ].strip()
        if not said.endswith("…"):
            self.assertEqual(said, LONG)
        else:
            # Cropped past two rows only, and on a word.
            self.assertTrue(LONG.startswith(said[:-1].rstrip()), said)
            cut = len(said[:-1].rstrip())
            self.assertIn(LONG[cut : cut + 1], (" ", ","), said)

    def test_at_60(self):
        self.check(60)

    def test_at_80(self):
        self.check(80)

    def test_at_120(self):
        self.check(120)

    def test_at_80_the_whole_sentence_is_on_screen(self):
        rows = self.rows(LONG, 80)
        shown = " ".join(r[len(fog.GUTTER) + 2 :].strip() for r in rows[:2])
        for word in LONG.split():
            self.assertIn(word, shown)
        self.assertNotIn("…", shown)

    def test_past_two_rows_it_is_cut_on_a_word(self):
        rows = self.rows(LONG * 3, 60)
        self.assertEqual(len(rows), 3, rows)
        self.assertTrue(rows[1].rstrip().endswith("…"), rows[1])
        for r in rows:
            self.assertEqual(render.visible_len(r), 60, repr(r))

    def test_one_word_longer_than_the_row_is_broken_by_cells(self):
        word = "x" * 200
        rows = self.rows(word, 60)
        self.assertEqual(len(rows), 3, rows)
        for r in rows:
            self.assertEqual(render.visible_len(r), 60, repr(r))

    def test_wide_text_is_measured_in_cells(self):
        doing = "設定ファイルの読み込みと保存の処理を調べています" * 2
        for cols in (60, 80, 120):
            for r in self.rows(doing, cols):
                self.assertEqual(render.visible_len(r), cols, repr(r))


class AShortOneIsAsItWas(_Head):
    def test_two_rows_at_every_width(self):
        for cols in (60, 80, 120):
            rows = self.rows(SHORT, cols)
            self.assertEqual(len(rows), 2, rows)
            self.assertIn(SHORT, rows[0])
            self.assertIn("↳", rows[1])
            for r in rows:
                self.assertEqual(render.visible_len(r), cols, repr(r))

    def test_waiting_holds_the_clocks_place(self):
        rows = self.rows(LONG, 80, hold="waiting")
        self.assertTrue(rows[0].rstrip().endswith("waiting"), rows[0])
        self.assertNotIn("waiting", rows[1])


if __name__ == "__main__":
    unittest.main()
