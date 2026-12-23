"""The palette, in the real binary, under a pty, read off the screen."""

from __future__ import annotations

import pty
import re
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tests"))

from pty_screen import HAVE_PYTE, Driver  # noqa: E402


def _text(rows) -> str:
    return "\n".join(rows)


@unittest.skipUnless(
    hasattr(pty, "fork") and HAVE_PYTE, "needs a pty and pyte"
)
class ThePaletteInTheRealProgram(unittest.TestCase):
    """One boot, several keystrokes, a screen after each."""

    frames: dict[str, list[str]] = {}

    @classmethod
    def setUpClass(cls):
        with Driver(cols=100, rows=40) as d:
            cls.frames = d.run(
                [
                    # A fourth element gates the frame on
                    # text (see Driver.run); the absences
                    # keep a fixed wait.
                    ("typed", b"/sk", 6.0, "/skills"),
                    ("moved", b"\x1b[B", 1.2),  # Down
                    ("escaped", b"\x1b", 1.2),
                    ("retyped", b"/sk", 6.0, "/skills"),
                    ("cleared", b"\x7f\x7f\x7f", 2.0),
                ]
            )

    # -- the control ------------------------------------------------------

    def test_the_program_actually_started(self):
        """Without this, every test below passes on an empty screen."""
        self.assertTrue(self.frames, "the pty produced no frames at all")
        self.assertIn("typed", self.frames)
        self.assertIn("commands", _text(self.frames["boot"]))

    # -- what typing a slash does -----------------------------------------

    def test_typing_a_slash_lists_matching_commands(self):
        screen = _text(self.frames["typed"])
        self.assertNotIn(
            "no match", screen, "the palette resolved no rows in the real app"
        )
        self.assertIn("/skin", screen)
        self.assertIn("/skills", screen)

    def test_it_shows_each_command_with_its_help(self):
        # The help is a sentence now, capitalised as `/help` prints it.
        self.assertIn("Switch skin", _text(self.frames["typed"]))

    def test_it_says_how_to_drive_it(self):
        screen = _text(self.frames["typed"])
        self.assertIn("choose", screen)
        self.assertIn("esc", screen)

    def test_it_says_how_much_of_the_list_is_hidden(self):
        rule = [r for r in self.frames["typed"] if "Commands" in r]
        self.assertTrue(rule, "the list has no titled rule")
        self.assertRegex(rule[0], re.compile(r"\d+ of \d+"))

    def test_the_arrow_moves_the_highlight(self):
        # Compared against the earlier frame rather than hardcoded, so
        # restyling the marker does not silently pass.
        self.assertNotEqual(
            self.frames["typed"],
            self.frames["moved"],
            "Down changed nothing on screen",
        )

    def test_escape_closes_it_and_clears_the_bare_word(self):
        rows = self.frames["escaped"]
        self.assertNotIn("/skills", _text(rows), "the list stayed up")
        self.assertFalse(
            any("❯ /sk" in r for r in rows), "escape kept the bare word"
        )

    def test_the_palette_comes_back_after_escape(self):
        self.assertIn("/skills", _text(self.frames["retyped"]))

    def test_deleting_the_slash_leaves_no_list_behind(self):
        self.assertNotIn("/skills", _text(self.frames["cleared"]))


if __name__ == "__main__":
    unittest.main()
