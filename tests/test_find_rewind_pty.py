"""^F and Esc Esc in the real program, read off the screen."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tests"))

from pty_screen import HAVE_PYTE, Driver  # noqa: E402


@unittest.skipUnless(HAVE_PYTE, "pyte is a dev dependency")
class FindAndRewindUnderAPty(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with Driver(cols=100, rows=30) as d:
            cls.frames = d.run(
                [
                    ("provider", b"/provider use stub\r", 3.0),
                    ("asked", b"hello there\r", 40.0, "pong"),
                    ("task", b"do the task\r", 45.0, "Turn"),
                    ("find", b"\x06", 4.0, "type to find"),
                    ("typed", b"pong", 4.0, " of "),
                    ("closed", b"\x1b", 1.5),
                    ("once", b"\x1b", 0.15),
                    ("picker", b"\x1b", 6.0, "Rewind"),
                    ("page", b"\r", 4.0, "The conversation and the files"),
                    ("rewound", b"\r", 10.0, "rewound to message"),
                ]
            )

    def screen(self, name: str) -> str:
        return "\n".join(self.frames[name])

    def test_ctrl_f_opens_the_bar_over_the_composer(self):
        rows = self.frames["find"]
        bar = next(i for i, r in enumerate(rows) if "find" in r and "◤" in r)
        self.assertIn("❯", rows[bar + 1])
        self.assertTrue(rows[bar + 2].startswith("◣"), rows[bar + 2])

    def test_typing_counts_the_hits(self):
        self.assertRegex(self.screen("typed"), r"\d+ of \d+")

    def test_escape_takes_the_bar_away(self):
        self.assertNotIn("type to find", self.screen("closed"))
        self.assertNotRegex(self.screen("closed"), r"━ \d+ of \d+")

    def test_esc_esc_lists_the_prompts_with_what_changed(self):
        rows = self.frames["picker"]
        # The highlighted row is the newest, and it opens the list.
        newest = next(
            i for i, r in enumerate(rows) if "❯" in r and "do the task" in r
        )
        self.assertIn("no files", rows[newest])
        self.assertIn("hello there", rows[newest + 1])

    def test_every_row_says_when_it_was_sent(self):
        """The first prompt's time went missing: the history is reloaded from
        the database between turns, without the stored times."""
        shown = self.screen("picker")
        self.assertRegex(shown, r"do the task.*\d\d:\d\d")
        self.assertRegex(shown, r"hello there.*\d\d:\d\d")

    def test_enter_on_a_prompt_opens_its_page_and_rewinds_nothing(self):
        shown = self.screen("page")
        self.assertIn("The conversation", shown)
        self.assertIn("The files alone", shown)
        self.assertNotIn("rewound to message", shown)

    def test_enter_rewinds_and_hands_the_prompt_back(self):
        rows = self.frames["rewound"]
        self.assertIn("rewound to message 2", "\n".join(rows))
        top = max(i for i, r in enumerate(rows) if r.startswith("◤"))
        self.assertIn("do the task", rows[top + 1])


if __name__ == "__main__":
    unittest.main()
