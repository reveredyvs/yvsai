"""A cropped label has to keep the part that says which row it is."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.ui.render import elide  # noqa: E402


class ItKeepsBothEnds(unittest.TestCase):
    def test_a_short_string_is_untouched(self):
        self.assertEqual(elide("short", 20), "short")

    def test_exactly_the_limit_is_untouched(self):
        self.assertEqual(elide("x" * 20, 20), "x" * 20)

    def test_it_never_exceeds_the_width(self):
        for w in range(4, 40):
            with self.subTest(w=w):
                self.assertLessEqual(len(elide("a" * 100, w)), w)

    def test_the_tail_survives(self):
        """Where model ids differ."""
        got = elide("openrouter:deepseek/deepseek-v4-flash", 26)
        self.assertTrue(got.endswith("flash"), got)

    def test_the_head_survives_too(self):
        got = elide("openrouter:deepseek/deepseek-v4-flash", 26)
        self.assertTrue(got.startswith("openrouter"), got)

    def test_two_ids_differing_only_at_the_end_stay_different(self):
        """The whole point."""
        a = elide("openrouter:deepseek/deepseek-v4-flash", 24)
        b = elide("openrouter:deepseek/deepseek-v4-pro", 24)
        self.assertNotEqual(a, b)

    def test_it_marks_that_something_was_removed(self):
        self.assertIn("…", elide("a" * 60, 20))

    def test_a_tiny_width_still_returns_something_usable(self):
        for w in (1, 2, 3, 4, 5):
            with self.subTest(w=w):
                got = elide("abcdefghij", w)
                self.assertTrue(got)
                self.assertLessEqual(len(got), w)

    def test_empty_and_none_are_safe(self):
        self.assertEqual(elide("", 10), "")
        self.assertEqual(elide(None, 10), "")


if __name__ == "__main__":
    unittest.main()
