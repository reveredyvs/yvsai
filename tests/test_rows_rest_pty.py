"""The rows `test_rows_rest` draws, read off a real terminal."""

from __future__ import annotations

import re
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tests"))

from pty_screen import HAVE_PYTE, Driver, FeedHandler  # noqa: E402

TODO = [
    {"text": "Survey every tool row", "state": "done"},
    {"text": "Write the failing tests", "state": "doing"},
    {"text": "Draw the sheet", "state": "pending"},
]


class RowsHandler(FeedHandler):
    """One tool a round, each with a line of prose ahead of it so the rows are
    separate batches rather than one verb's run."""

    def rounds(self):
        return [
            ("Who is here.", "agents_here", {}),
            ("The plan.", "todo", {"items": TODO}),
            (
                "Saving it.",
                "memory_write",
                {
                    "name": "rows-read-as-words",
                    "kind": "project",
                    "tier": "durable",
                    "description": "Every tool row says what happened in words",
                    "body": "A row names the thing.\n\nThe result says "
                    "what happened, in a word or two.",
                },
            ),
            (
                "Finding it.",
                "memory_search",
                {"query": "rows words", "limit": 5},
            ),
            # A job check between the two memory calls, or they
            # batch under one verb and the head says `2 calls`.
            ("The jobs.", "job_status", {}),
            ("Every page.", "memory_list", {}),
            ("The goal.", "goal", {}),
            ("Loading the pad.", "tool_search", {"names": ["scratch_write"]}),
            (
                "A note.",
                "scratch_write",
                {"text": "Row.prose is never set for tool rows"},
            ),
        ]


RAW = (
    re.compile(r"\w=\S"),
    re.compile(r"[{}\[\]]"),
    re.compile(r"\b(True|False|None)\b"),
)


def band(frame: list[str]) -> list[str]:
    return [ln for ln in frame if ln.startswith("  ┆ ")]


def row(frame: list[str], verb: str, needle: str) -> str:
    for ln in band(frame):
        if verb in ln and needle in ln:
            return ln
    raise AssertionError(
        f"no {verb} row with {needle!r} in:\n" + "\n".join(band(frame))
    )


@unittest.skipUnless(HAVE_PYTE, "pyte is not installed")
class TheRowsOnATerminal(unittest.TestCase):
    frames: dict[int, list[str]] = {}

    @classmethod
    def setUpClass(cls):
        for cols in (80, 120):
            with Driver(cols=cols, rows=60, handler=RowsHandler) as d:
                got = d.run([("done", b"do the task\r", 90.0, b"Turn")])
            cls.frames[cols] = got["done"]

    def test_no_row_carries_a_raw_value(self):
        for cols, frame in self.frames.items():
            for ln in band(frame):
                if "Turn" in ln:
                    continue
                with self.subTest(cols=cols, row=ln):
                    for pat in RAW:
                        self.assertIsNone(pat.search(ln), pat.pattern)
                    self.assertFalse(ln.rstrip().endswith(" done"), ln)

    def test_each_row_says_its_own_word(self):
        for cols, frame in self.frames.items():
            with self.subTest(cols=cols):
                self.assertIn(
                    "only you", row(frame, "Agents", "this directory")
                )
                todo = row(frame, "Todo", "Write the failing tests")
                self.assertIn("2 of 3 left", todo)
                saved = row(frame, "Memory", "rows-read-as-words ·")
                # The store where the column holds it, which at
                # 80 beside the side strip it does not.
                self.assertIn(
                    "saved · every project" if cols == 120 else "saved",
                    saved,
                )
                self.assertIn("1 match", row(frame, "Memory", "rows words"))
                self.assertIn("1 page", row(frame, "Memory", "every page"))
                self.assertIn("no jobs", row(frame, "Jobs", "every job"))
                self.assertIn(
                    "no goal", row(frame, "Goal", "the current goal")
                )
                note = row(frame, "Scratch", "Row.prose is never set")
                self.assertIn("noted", note)

    def test_a_write_is_one_row(self):
        for cols, frame in self.frames.items():
            with self.subTest(cols=cols):
                notices = [ln for ln in band(frame) if "✦ Memory" in ln]
                self.assertEqual(notices, [])

    def test_nothing_runs_past_the_edge(self):
        for cols, frame in self.frames.items():
            for ln in band(frame):
                with self.subTest(cols=cols, row=ln):
                    self.assertLessEqual(len(ln.rstrip()), cols)


if __name__ == "__main__":
    unittest.main()
