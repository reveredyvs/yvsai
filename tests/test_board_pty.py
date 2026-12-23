"""The agent board in the real binary, under a pty, read off the grid."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from pty_screen import HAVE_PYTE, Driver  # noqa: E402


def _has(rows, text) -> bool:
    return any(text in r for r in rows)


@unittest.skipUnless(HAVE_PYTE, "pyte is a pinned test dependency")
class TheBoardUnderAPty(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with Driver(cols=80, rows=24) as d:
            cls.frames = d.run(
                [
                    ("open", b"/agents\r", 15.0, "this folder"),
                    ("closed", b"\x1b", 1.5),
                    ("again", b"/agents\r", 15.0, "this folder"),
                    ("ctrl_c", b"\x03", 1.5),
                    ("alive", b"/agents\r", 15.0, "this folder"),
                ]
            )

    def test_bare_agents_opens_the_board_in_the_transcripts_place(self):
        rows = self.frames["open"]
        self.assertTrue(_has(rows, "agents"), "\n".join(rows))
        self.assertTrue(_has(rows, "no agents"), "\n".join(rows))
        # Its keys are the status line's, and nothing on the board says
        # a key it does not have.
        self.assertTrue(_has(rows, "esc back"), "\n".join(rows))
        self.assertFalse(_has(rows, "m message"))

    def test_the_board_fits_the_window(self):
        top = next(r for r in self.frames["open"] if "this folder" in r)
        self.assertTrue(top.startswith("◤") and "◥" in top, top)
        rest = top[top.rindex("◥") + 1 :]
        self.assertTrue(rest == "" or rest.startswith("┆"), top)
        self.assertNotIn("━", rest, top)
        self.assertLessEqual(len(top), 80)

    def test_escape_puts_the_transcript_back(self):
        rows = self.frames["closed"]
        self.assertFalse(_has(rows, "this folder"), "\n".join(rows))
        self.assertTrue(_has(rows, "commands"), "\n".join(rows))

    def test_control_c_closes_it_and_the_program_stays(self):
        self.assertFalse(_has(self.frames["ctrl_c"], "this folder"))
        self.assertTrue(_has(self.frames["alive"], "this folder"))


if __name__ == "__main__":
    unittest.main()
