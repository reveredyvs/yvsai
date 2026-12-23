from __future__ import annotations

import os
import pty
import sys
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tests"))

from pty_screen import HAVE_PYTE, ROOT, Driver, FeedHandler  # noqa: E402

# (thought, tool, args) a round; the fourth round does not think, so its call
# lands in the batch of the third's.
FIVE = [
    (
        "Read the project file first, to see what it calls itself.",
        "read_file",
        {"path": str(ROOT / "pyproject.toml"), "limit": 5},
    ),
    (
        "Then the makefile, for the test target.",
        "read_file",
        {"path": str(ROOT / "Makefile"), "limit": 5},
    ),
    (
        "Now an echo, to prove the shell answers.",
        "bash",
        {"command": "echo one"},
    ),
    ("", "bash", {"command": "echo two"}),
    (
        "One more read to close it.",
        "read_file",
        {"path": str(ROOT / "pyproject.toml"), "limit": 3},
    ),
]
FINAL_THOUGHT = "Everything is read, so answer now."
# A prefix of each thought that survives the argument column at 80.
SAID = ["Read the project", "Then the make", "Now an echo", "One more read"]
SLOW_ROUND = 2  # the third round thinks for about four seconds
EXPECTED = [
    ("Think", SAID[0]),
    ("Read", ""),
    ("Think", SAID[1]),
    ("Read", ""),
    ("Think", SAID[2]),
    ("Bash", "2 calls"),
    ("Think", SAID[3]),
    ("Read", ""),
    ("Think", "Everything is"),
]


class FiveRounds(FeedHandler):
    def rounds(self):
        return FIVE

    def reason_pause(self, done: int) -> float:
        return 1.0 if done == SLOW_ROUND else 0.05

    def final_reason(self) -> str:
        return FINAL_THOUGHT


def band(rows: list[str]) -> list[str]:
    """The band's rail rows between the user's line and the footer."""
    start = next(i for i, r in enumerate(rows) if "do the task" in r)
    out = []
    for r in rows[start + 1 :]:
        if "⧫ Turn" in r:
            break
        if "┆ ✵ " in r or "┆ ⧫ " in r or "┆ ✗ " in r or "┆ ◍ " in r:
            out.append(r)
    return out


def verb(row: str) -> str:
    rail = row.index("┆ ") + 2
    return row[rail + 2 :].split()[0]


def thinks(rows: list[str]) -> list[str]:
    return [r for r in rows if "┆ ✵ Think" in r]


def edge(row: str) -> int:
    """Where the row's own text ends: left of the side column's rail when the
    column is up, which is the first `┆` after the band's own."""
    side = row.find("┆", row.index("┆") + 1)
    return len((row[:side] if side > 0 else row).rstrip())


@unittest.skipUnless(
    hasattr(pty, "fork") and HAVE_PYTE, "needs a pty and pyte"
)
class _Band:
    COLS = 0
    frames: dict[str, list[str]] = {}

    @classmethod
    def setUpClass(cls):
        with Driver(cols=cls.COLS, rows=40, handler=FiveRounds) as d:
            cls.frames = {}
            os.write(d.fd, b"do the task\r")
            # Mid-thought: the second round's thought has landed as
            # its own row and the third round's live row is up.
            end = time.time() + 30
            while time.time() < end:
                d._pump(0.2)
                rows = band(d.snap())
                if (
                    any(SAID[1] in r for r in rows)
                    and rows
                    and "┆ ✵ Think" in rows[-1]
                    and SAID[2][:6] in rows[-1]
                ):
                    cls.frames["mid"] = rows
                    break
            d._pump_until("⧫ Turn".encode(), 40.0)
            d._pump(0.5)
            cls.frames["turn"] = d.snap()
            os.write(d.fd, b"\x1c")
            d._pump(1.5)
            cls.frames["moved"] = d.snap()

    def mid(self) -> list[str]:
        self.assertIn(
            "mid",
            self.frames,
            "never saw the second round's own row with the third's live "
            "row under it",
        )
        return self.frames["mid"]

    # -- while it thinks ---------------------------------------------------

    def test_the_round_thinking_ticks_at_the_bottom_of_the_band(self):
        mid = self.mid()
        live = [r for r in mid if "┆ ✵ Think" in r and SAID[2][:6] in r]
        self.assertEqual(len(live), 1, "\n".join(mid))
        self.assertIs(live[0], mid[-1], "\n".join(mid))
        self.assertRegex(live[0], r"\d\.\ds ⋯")

    def test_the_rounds_before_it_keep_their_own_rows(self):
        mid = self.mid()
        got = [(verb(r), r) for r in mid[:-1]]
        self.assertEqual(
            [v for v, _ in got], ["Think", "Read", "Think", "Read"], mid
        )
        self.assertIn(SAID[0], got[0][1])
        self.assertIn(SAID[1], got[2][1])

    # -- after the turn ----------------------------------------------------

    def test_every_thought_is_a_row_between_the_calls_it_came_between(self):
        rows = band(self.frames["turn"])
        self.assertEqual(len(rows), len(EXPECTED), "\n".join(rows))
        for row, (want, text) in zip(rows, EXPECTED, strict=True):
            self.assertEqual(verb(row), want, row)
            self.assertIn(text, row)

    def test_the_footer_counts_every_call(self):
        footer = [r for r in self.frames["turn"] if "⧫ Turn" in r]
        self.assertEqual(len(footer), 1, self.frames["turn"])
        self.assertIn("5 calls", footer[0])

    def test_no_live_row_is_left_behind(self):
        rows = band(self.frames["turn"])
        self.assertFalse([r for r in rows if "Think   …" in r], rows)
        self.assertFalse([r for r in rows if "◍" in r], rows)

    def test_every_think_row_ends_at_the_bands_edge(self):
        rows = band(self.frames["turn"])
        edges = {edge(r) for r in thinks(rows)}
        self.assertEqual(len(edges), 1, "\n".join(thinks(rows)))
        self.assertEqual(edges.pop(), max(edge(r) for r in rows))

    # -- after the edge moves ----------------------------------------------

    def test_every_think_row_follows_the_edge(self):
        # `c-\\` shows or hides the side column, which is a resize
        # through the one re-bake
        before = thinks(band(self.frames["turn"]))
        after = thinks(band(self.frames["moved"]))
        self.assertEqual(len(after), len(before))
        old = {edge(r) for r in before}
        new = {edge(r) for r in after}
        self.assertEqual(len(new), 1, "\n".join(after))
        self.assertNotEqual(new, old, "the edge never moved")
        moved = band(self.frames["moved"])
        self.assertEqual(new.pop(), max(edge(r) for r in moved))


class At80(_Band, unittest.TestCase):
    COLS = 80


class At120(_Band, unittest.TestCase):
    COLS = 120


if __name__ == "__main__":
    unittest.main()
