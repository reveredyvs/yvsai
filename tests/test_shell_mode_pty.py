"""Shell mode in the real program, read off the screen at 80 and 120."""

from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tests"))

from pty_screen import HAVE_PYTE, SEEN, Driver  # noqa: E402

BS = b"\x7f"
SINGLE = "! shell · runs here, then the model replies"
DOUBLE = "!! shell · runs here, the model sees it later"


def _posts() -> list[dict]:
    return [s for s in SEEN if s["method"] == "POST"]


class _AtWidth:
    COLS = 80

    @classmethod
    def setUpClass(cls):
        cls.frames: dict[str, dict] = {}
        cls.posts: dict[str, int] = {}
        with Driver(cols=cls.COLS, rows=30) as d:
            cls.model = "stub-model"
            for name, keys, wait, until in (
                ("bang", b"!", 4.0, SINGLE),
                ("bangbang", b"!", 4.0, DOUBLE),
                ("back", BS, 4.0, SINGLE),
                # The banner names the model too, so this one
                # waits on nothing and the half second after it
                # is the wait.
                ("rest", BS, 1.0, "\x00"),
                ("typed", b"!!echo $((6*7))xyz", 4.0, "echo $((6*7))xyz"),
                ("ran", b"\r", 15.0, "Shell"),
                ("typed2", b"!echo $((7*6))abc", 4.0, "echo $((7*6))abc"),
                ("answered", b"\r", 20.0, "pong"),
            ):
                os.write(d.fd, keys)
                d._pump_until(until.encode(), wait)
                d._pump(0.5)
                cls.posts[name] = len(_posts())
                cls.frames[name] = {
                    "rows": [ln.rstrip() for ln in d.screen.display],
                    "fg": [
                        [d.screen.buffer[y][x].fg for x in range(cls.COLS)]
                        for y in range(d.rows)
                    ],
                }
            cls.sent = _posts()

    def rows(self, name: str) -> list[str]:
        return self.frames[name]["rows"]

    def closing(self, name: str) -> int:
        """The closing rule's row: the last one opened by its cap."""
        rows = self.rows(name)
        return max(i for i, r in enumerate(rows) if r.lstrip().startswith("◣"))

    def composer(self, name: str) -> str:
        return self.rows(name)[self.closing(name) - 1]

    def test_a_bang_is_the_prompt_and_the_words_under_it(self):
        self.assertEqual(self.composer("bang").strip(), "!")
        self.assertIn(SINGLE, self.rows("bang")[self.closing("bang")])

    def test_a_second_bang_is_the_double_mark(self):
        self.assertEqual(self.composer("bangbang").strip(), "!!")
        rule = self.rows("bangbang")[self.closing("bangbang")]
        self.assertIn(DOUBLE, rule)

    def test_backspace_steps_back_to_rest(self):
        self.assertEqual(self.composer("back").strip(), "!")
        self.assertIn(SINGLE, self.rows("back")[self.closing("back")])
        rest = self.rows("rest")[self.closing("rest")]
        self.assertNotIn("shell ·", rest)
        self.assertIn(self.model, rest)
        self.assertNotIn("!", self.composer("rest"))

    def test_both_rules_and_the_prompt_are_one_colour_only_in_the_mode(self):
        f = self.frames["bang"]
        y = self.closing("bang")
        top = y - 2
        mark = f["fg"][y - 1][f["rows"][y - 1].index("!")]
        self.assertEqual(f["fg"][y][f["rows"][y].index("━━")], mark)
        self.assertEqual(f["fg"][top][f["rows"][top].index("━━")], mark)
        rest = self.frames["rest"]
        ry = self.closing("rest")
        self.assertNotEqual(rest["fg"][ry][rest["rows"][ry].index("━━")], mark)

    def test_the_line_is_typed_without_its_mark(self):
        self.assertEqual(self.composer("typed").strip(), "!! echo $((6*7))xyz")
        self.assertEqual(self.composer("typed2").strip(), "! echo $((7*6))abc")

    def test_a_double_bang_line_runs_and_asks_the_model_nothing(self):
        text = "\n".join(self.rows("ran"))
        self.assertIn("Shell   echo $((6*7))xyz", text)
        # Its output, under the row and open, and how it ended on the
        # row.
        self.assertIn("exit 0", text)
        rows = self.rows("ran")
        at = next(i for i, r in enumerate(rows) if "Shell   echo" in r)
        self.assertIn("42xyz", rows[at + 1], text)
        self.assertEqual(self.posts["ran"], self.posts["rest"])
        rule = self.rows("ran")[self.closing("ran")]
        self.assertIn(self.model, rule)
        self.assertNotIn("shell ·", rule)

    def test_a_bang_line_runs_and_the_model_reads_its_output(self):
        self.assertGreater(self.posts["answered"], self.posts["typed2"])
        said = "\n".join(
            str(m.get("content"))
            for m in self.sent[-1]["body"]["messages"]
            if m.get("role") == "user"
        )
        self.assertIn("42abc", said)
        self.assertIn("42xyz", said)

    def test_every_row_fits_its_line(self):
        for name, frame in self.frames.items():
            for r in frame["rows"]:
                self.assertLessEqual(len(r), self.COLS, (name, r))


@unittest.skipUnless(HAVE_PYTE, "pyte is a dev dependency")
class At80(_AtWidth, unittest.TestCase):
    COLS = 80


@unittest.skipUnless(HAVE_PYTE, "pyte is a dev dependency")
class At120(_AtWidth, unittest.TestCase):
    COLS = 120


if __name__ == "__main__":
    unittest.main()
