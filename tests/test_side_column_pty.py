"""The side column in the real binary, under a pty, read off the grid."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from pty_screen import HAVE_PYTE, Driver, FeedHandler  # noqa: E402

SCRATCH = tempfile.mkdtemp(prefix="yvsai-side-pty-")
GOAL = "Find today's gold price in dollars per ounce from two sources."
BRIEF = dict(
    role="a senior researcher who checks prices against two sources",
    done_when="two sources agree within a dollar",
    report="the price, the two sources and the time read",
)


class Feed(FeedHandler):
    def rounds(self):
        # The child's own requests say no "do the task", so it is
        # answered "pong", reports, and waits: it stays in the tree.
        return [
            (
                "Notes first, so the price has somewhere to go.",
                "write_file",
                {
                    "path": f"{SCRATCH}/notes.md",
                    "content": "gold\n\nprice: pending\n",
                    "doing": "Writing the notes file the price will go in",
                },
            ),
            (
                "A researcher for the price, so this turn stays free.",
                "subagent_spawn",
                dict(BRIEF, name="gold-price", type="researcher", goal=GOAL),
            ),
            (
                "Wait for it rather than poll.",
                "subagent_wait",
                {"names": ["gold-price"], "timeout": 60},
            ),
        ]

    def final(self):
        return "The researcher reported; the notes are written."


def _col(rows, at):
    """What stands right of the transcript: from the column's rail on."""
    out = []
    for r in rows:
        i = r.find("┆", at)
        out.append(r[i:] if i >= 0 else "")
    return out


@unittest.skipUnless(HAVE_PYTE, "pyte is a pinned test dependency")
class TheColumnUnderAPty(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with Driver(cols=140, rows=44, handler=Feed) as d:
            cls.frames = d.run(
                [
                    ("turn", b"do the task\r", 90.0, "notes are written"),
                    ("settle", b"", 2.5),
                    ("tab", b"\t", 1.5),
                    ("down", b"\x1b[B", 1.0),
                    ("watch", b"\r", 4.0, "watch only"),
                    ("back", b"\x1b", 1.5),
                    ("out", b"\x1b", 1.5),
                ]
            )
            d.resize(96, 44)
            cls.frames.update(d.run([("narrow", b"", 2.5)]))
        cls.cut = 140 - 40  # never left of where the column can start

    def dump(self, name):
        return "\n".join(self.frames[name])

    def col(self, name):
        return [r for r in _col(self.frames[name], self.cut) if r.strip("┆ ")]

    def has(self, name, text):
        return any(text in r for r in self.col(name))

    def test_the_turn_fills_the_column(self):
        self.assertTrue(self.has("settle", "Agents"), self.dump("settle"))
        self.assertTrue(self.has("settle", "gold-price"), self.dump("settle"))
        files = next(r for r in self.col("settle") if "Files" in r)
        self.assertIn("+3 −0", files)
        self.assertTrue(
            self.has("settle", "notes.md") or self.has("settle", "/n…")
        )
        self.assertTrue(self.has("settle", "Window"), self.dump("settle"))

    def test_the_compaction_line_is_a_share_of_the_window(self):
        # The window is 33k and compaction fires at 80% of it: the line
        # says about 26k, never the product of the two.
        line = next(r for r in self.col("settle") if "compacts at" in r)
        self.assertRegex(line, r"compacts at 2[0-9]k", line)

    def test_tab_on_an_empty_composer_gives_the_column_the_keys(self):
        last = self.frames["tab"][-1]
        self.assertIn("↑↓ move", last)
        self.assertIn("esc back", last)
        self.assertIn("tab column", self.frames["settle"][-1])

    def test_enter_on_the_agent_widens_the_column_into_its_watch(self):
        rows = self.frames["watch"]
        head = next(r for r in rows if "watch only" in r)
        self.assertIn("gold-price", head)
        self.assertTrue(any("gold price in dollars" in r for r in rows))
        rail = head.index("┆")
        before = next(r for r in self.frames["settle"] if "Agents" in r)
        self.assertLess(rail, before.index("┆"))
        for r in rows:
            self.assertLessEqual(len(r), 140)

    def test_escape_steps_back_then_gives_the_keys_back(self):
        self.assertFalse(
            any("watch only" in r for r in self.frames["back"]),
            self.dump("back"),
        )
        self.assertIn("↑↓ move", self.frames["back"][-1])
        self.assertNotIn("↑↓ move", self.frames["out"][-1])

    def test_at_96_the_strip_stands_and_nothing_is_wider(self):
        rows = self.frames["narrow"]
        self.assertFalse(any("Files" in r for r in rows), self.dump("narrow"))
        for r in rows:
            self.assertLessEqual(len(r), 96, r)


if __name__ == "__main__":
    unittest.main()
