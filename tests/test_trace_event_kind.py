"""The event kind is the harness's, and a field may not take it."""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.core.trace import Tracer  # noqa: E402


def _rows(tmp: str, calls) -> list[dict]:
    """Run `calls` against a real Tracer and read the file back."""
    t = Tracer()
    t._path = Path(tmp) / "trace.jsonl"
    t.enabled = True
    t.session = "s1"
    for kind, fields in calls:
        t.event(kind, **fields)
    t.close()
    return [
        json.loads(line)
        for line in t._path.read_text().splitlines()
        if line.strip()
    ]


class AFieldCannotRenameTheEvent(unittest.TestCase):
    def test_a_kind_field_does_not_become_the_event_kind(self):
        # The bug, as the nudge row hit it.
        with TemporaryDirectory() as tmp:
            rows = _rows(tmp, [("nudge", {"kind": "goal", "changed": True})])
        self.assertEqual(rows[0]["kind"], "nudge")

    def test_the_colliding_field_is_kept_not_dropped(self):
        # Fixing the rename by discarding the field would lose which
        # note fired, which is the other half of the measurement.
        with TemporaryDirectory() as tmp:
            rows = _rows(tmp, [("nudge", {"kind": "goal", "changed": True})])
        self.assertEqual(rows[0]["kind_"], "goal")
        self.assertIs(rows[0]["changed"], True)

    def test_the_session_and_clock_are_also_the_harness_s(self):
        with TemporaryDirectory() as tmp:
            rows = _rows(tmp, [("turn_start", {"s": "other", "t": 0})])
        self.assertEqual(rows[0]["s"], "s1")
        self.assertNotEqual(rows[0]["t"], 0)
        self.assertEqual(rows[0]["s_"], "other")
        self.assertEqual(rows[0]["t_"], 0)

    def test_an_ordinary_field_is_untouched(self):
        # The control. A guard that renamed everything would be worse
        # than the bug it fixes.
        with TemporaryDirectory() as tmp:
            rows = _rows(tmp, [("nudge", {"kinds": ["goal"], "rounds": 8})])
        self.assertEqual(rows[0]["kind"], "nudge")
        self.assertEqual(rows[0]["kinds"], ["goal"])
        self.assertEqual(rows[0]["rounds"], 8)
        self.assertNotIn("kinds_", rows[0])


class TheNudgeRowIsFindable(unittest.TestCase):
    def test_every_nudge_row_reads_back_as_a_nudge(self):
        fired = [
            ("nudge", {"kind": "goal", "changed": True}),
            ("nudge", {"kind": "nogoal", "changed": False}),
            ("nudge", {"kinds": ["todo", "learn"], "changed": None}),
            ("turn_start", {"rounds": 1}),
        ]
        with TemporaryDirectory() as tmp:
            rows = _rows(tmp, fired)
        self.assertEqual(len([r for r in rows if r["kind"] == "nudge"]), 3)
