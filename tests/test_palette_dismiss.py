"""Escape hides the palette for THIS line, not for the session."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.ui.palette import Palette  # noqa: E402


class DismissIsPerLine(unittest.TestCase):
    def test_new_text_revives_a_dismissed_palette(self):
        p = Palette()
        self.assertTrue(p.open_for("/"))
        p.dismissed = True  # what Escape does in screen.py
        self.assertFalse(p.open_for("/"))
        self.assertTrue(p.open_for("/m"), "typing on must reopen it")

    def test_clearing_and_retyping_the_slash_reopens(self):
        p = Palette()
        p.open_for("/mod")
        p.dismissed = True
        self.assertFalse(p.open_for("/mod"))
        p.open_for("")  # Ctrl-U, or backspace to nothing
        self.assertTrue(p.open_for("/"))

    def test_same_text_stays_dismissed(self):
        p = Palette()
        p.open_for("/skin")
        p.dismissed = True
        for _ in range(3):
            self.assertFalse(p.open_for("/skin"))


if __name__ == "__main__":
    unittest.main()
