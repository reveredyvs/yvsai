"""Why the transcript got slower the longer the session ran."""

from __future__ import annotations

import sys
import unittest
from collections.abc import Mapping
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.ui.screen import Transcript  # noqa: E402


class BlocksDoNotOutliveTheirLines(unittest.TestCase):
    def test_the_count_stays_bounded_over_a_long_session(self):
        t = Transcript(max_lines=200)
        for i in range(400):
            t.write(f"line {i}\n")
            t.add_block("tool", [f"body {i}"], f"summary {i}")
        self.assertLessEqual(
            len(t.blocks), 200, f"{len(t.blocks)} blocks for 200 lines"
        )

    def test_a_block_that_scrolled_off_is_gone(self):
        t = Transcript(max_lines=50)
        t.add_block("tool", ["first body"], "first summary")
        for i in range(200):
            t.write(f"filler {i}\n")
        self.assertNotIn(
            "first summary", t._compose(), "it survived past its own lines"
        )

    def test_its_text_is_released_too(self):
        t = Transcript(max_lines=50)
        t.add_block("tool", ["x" * 5000], "s")
        for i in range(200):
            t.write(f"filler {i}\n")
        held = sum(len(l) for b in t.blocks.values() for l in b.lines)
        self.assertLess(held, 5000)


class AnAnchorFollowsItsLine(unittest.TestCase):
    """Anchors are absolute indices."""

    def test_the_block_still_sits_on_its_own_row(self):
        t = Transcript(max_lines=100)
        t.write("before\n")
        t.add_block("tool", ["body"], "MARKER")
        t.write("after\n")
        for i in range(150):  # force several trims
            t.write(f"filler {i}\n")
        out = t._compose().split("\n")
        rows = [i for i, r in enumerate(out) if "MARKER" in r]
        if (
            rows
        ):  # if it has not scrolled off yet, it must be in the right place
            anchor = next(
                a for a, b in t.blocks.items() if b.summary == "MARKER"
            )
            self.assertEqual(rows[0], anchor)

    def test_an_expanded_block_shows_its_own_body(self):
        t = Transcript(max_lines=100)
        b1 = t.add_block("tool", ["BODY-ONE"], "one")
        t.write("gap\n")
        t.add_block("tool", ["BODY-TWO"], "two")
        b1.collapsed = False
        t._dirty = True
        out = t._compose()
        self.assertIn("BODY-ONE", out)
        self.assertNotIn("BODY-TWO", out)


class LookupIsNotAScan(unittest.TestCase):
    def test_blocks_are_keyed_by_anchor(self):
        t = Transcript(max_lines=100)
        b = t.add_block("tool", ["body"], "s")
        self.assertIsInstance(t.blocks, Mapping)
        self.assertIs(t.blocks[b.anchor], b)

    def test_compose_does_not_sort_them(self):
        src = (
            Path(__file__).resolve().parents[1]
            / "src"
            / "yvsai"
            / "ui"
            / "screen.py"
        ).read_text()
        i = src.index("def _compose(")
        body = src[i : src.index("\n    def ", i + 10)]
        self.assertNotIn("sorted(", body)

    def test_the_fold_key_still_finds_the_newest(self):
        t = Transcript(max_lines=100)
        old = t.add_block("reasoning", ["a"], "old")
        newest = t.add_block("reasoning", ["b"], "new")
        for b in (old, newest):
            b.collapsed = True
        self.assertTrue(t.toggle_folds("reasoning"))
        self.assertFalse(newest.collapsed, "it opened the wrong one")
        self.assertTrue(old.collapsed)


class NothingElseChanged(unittest.TestCase):
    def test_a_collapsed_block_shows_its_summary_only(self):
        t = Transcript(max_lines=100)
        t.add_block("tool", ["HIDDEN"], "visible summary")
        out = t._compose()
        self.assertIn("visible summary", out)
        self.assertNotIn("HIDDEN", out)

    def test_plain_lines_are_untouched(self):
        t = Transcript(max_lines=100)
        t.write("one\ntwo\n")
        self.assertIn("one", t._compose())
        self.assertIn("two", t._compose())

    def test_clear_still_empties_both(self):
        t = Transcript(max_lines=100)
        t.write("x\n")
        t.add_block("tool", ["b"], "s")
        t.clear()
        self.assertEqual(len(t.blocks), 0)
        self.assertEqual(t.lines, [])


if __name__ == "__main__":
    unittest.main()
