"""A tool call's state, in its shape and not only in its colour."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))


from yvsai.ui import theme  # noqa: E402


class TheMarks(unittest.TestCase):
    def test_each_state_has_its_own_shape(self):
        t = theme.get("fool")
        marks = {t.tool_mark(s) for s in ("running", "ok", "failed")}
        self.assertEqual(len(marks), 3, "two states look alike")

    def test_they_are_single_width(self):
        # The head is aligned by eye against the result line below it;
        # a two-cell glyph shifts everything after it on that row only.
        t = theme.get("fool")
        for s in ("running", "ok", "failed"):
            with self.subTest(state=s):
                self.assertEqual(len(t.tool_mark(s)), 1)

    def test_an_unknown_state_falls_back_rather_than_raising(self):
        t = theme.get("fool")
        self.assertEqual(t.tool_mark("nonsense"), t.tool_glyph)

    def test_failure_is_not_the_same_shape_as_success(self):
        t = theme.get("fool")
        self.assertNotEqual(t.tool_mark("failed"), t.tool_mark("ok"))


if __name__ == "__main__":
    unittest.main()
