"""How wide a string prints."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))


class WhatItCounts(unittest.TestCase):
    def vis(self, s: str) -> int:
        from yvsai.ui.render import visible_len

        return visible_len(s)

    def test_ansi_costs_nothing(self):
        self.assertEqual(self.vis("\x1b[1mab\x1b[0m"), 2)

    def test_a_wide_glyph_costs_two_columns(self):
        self.assertEqual(self.vis("漢"), 2)

    def test_a_wide_glyph_among_narrow_ones(self):
        self.assertEqual(self.vis("a漢b"), 4)

    def test_box_drawing_stays_one_column(self):
        # The control. These are East Asian Ambiguous and already ship
        # across the whole program; treating them as wide would be a
        # regression dressed as a fix.
        for ch in "│─━┆▎╭╮╰╯":
            with self.subTest(ch=ch):
                self.assertEqual(self.vis(ch), 1)

    def test_the_empty_string_is_zero(self):
        self.assertEqual(self.vis(""), 0)


if __name__ == "__main__":
    unittest.main()
