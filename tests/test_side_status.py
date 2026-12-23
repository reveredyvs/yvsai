"""While the side column shows, the chrome does not say what it says."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from yvsai.core.harness import status_fields
from yvsai.ui import theme
from yvsai.ui.screen import Screen, Transcript


def _fields(column: bool) -> str:
    out = status_fields(
        model="",
        ctx_label="1M",
        ctx_pct=8,
        temp_c=None,
        jobs=[("make test", 12.0)],
        yolo=False,
        rag=False,
        agents_running=1,
        todos_open=2,
        workflows=1,
        column=column,
    )
    return "".join(t for _s, t in out)


class TheStatusLine(unittest.TestCase):
    def test_shown_it_leaves_out_what_the_column_carries(self):
        line = _fields(True)
        for mark in ("⏵", "⌸", "⬦", "⇶"):
            self.assertNotIn(mark, line)
        self.assertIn("1M 8%", line)

    def test_hidden_it_is_as_it_was(self):
        line = _fields(False)
        for mark in ("⏵", "⌸", "⬦", "⇶"):
            self.assertIn(mark, line)


class ThePlanStrip(unittest.TestCase):
    def setUp(self):
        self.sc = Screen(
            theme.get("fool", "night"),
            str(Path(tempfile.mkdtemp()) / "h"),
            Transcript(),
        )
        goal = SimpleNamespace(
            text="ship the column", proof="tests pass", at=0
        )
        todo = SimpleNamespace(
            items=[
                {"state": "doing", "text": "draw"},
                {"state": "pending", "text": "test"},
            ]
        )
        self.sc._goal = lambda: goal
        self.sc._plan = lambda: todo
        self.state = "hidden"
        self.sc.side = SimpleNamespace(state=lambda cols: self.state)

    def test_hidden_column_keeps_the_strip(self):
        self.assertEqual(self.sc._plan_height(), 2)

    def test_the_full_column_takes_its_place(self):
        self.state = "full"
        self.assertEqual(self.sc._plan_height(), 0)
        self.assertEqual(self.sc._plan_fragments(), [])

    def test_the_narrow_strip_does_not(self):
        self.state = "strip"
        self.assertEqual(self.sc._plan_height(), 2)


if __name__ == "__main__":
    unittest.main()
