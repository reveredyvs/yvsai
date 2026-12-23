"""The agent tree's traces, read a few appended bytes at a time."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))


def _row(**kw) -> str:
    return json.dumps(kw) + "\n"


class _Tree(unittest.TestCase):
    def setUp(self):
        from yvsai.core import tree_trace as tt

        self.tt = tt
        self.tmp = Path(tempfile.mkdtemp())
        self.mine = self.tmp / "trace.jsonl"
        self.kid = self.tmp / "kid.jsonl"
        self.mine.write_text("")
        self.kid.write_text("")
        self.tree = tt.TreeTrace(
            lambda: [("", "you", self.mine), ("a1", "agent scout", self.kid)]
        )

    def add(self, path: Path, text: str) -> None:
        with open(path, "a") as f:
            f.write(text)


class ThePass(_Tree):
    def test_routes_are_counted_with_who_ran_them(self):
        self.add(
            self.mine,
            _row(
                kind="tool_route",
                tool="bash",
                route="yolo",
                acts=True,
                row="rm -rf build",
                t=1.0,
            ),
        )
        self.add(
            self.kid,
            _row(
                kind="tool_route",
                tool="read_file",
                route="yolo",
                acts=False,
                row="a.py",
                t=2.0,
            ),
        )
        self.assertTrue(self.tree.poll())
        got = self.tree.unasked
        self.assertEqual([u.by for u in got], ["agent scout", "you"])
        self.assertEqual([u.acts for u in got], [False, True])

    def test_an_agent_is_tallied(self):
        self.add(
            self.kid,
            _row(
                kind="tool_run",
                tool="grep",
                doing="Looking for the sidebar",
                t=1.0,
            )
            + _row(kind="tool_result", tool="grep", ok=False, t=1.5)
            + _row(kind="turn_end", prompt=1000, cached=400, completion=50),
        )
        self.tree.poll()
        a = self.tree.per_agent["a1"]
        self.assertEqual((a.calls, a.failed, a.tokens), (1, 1, 650))
        self.assertEqual(a.last_doing, "Looking for the sidebar")

    def test_a_second_pass_reads_nothing_when_nothing_moved(self):
        self.add(self.mine, _row(kind="tool_route", tool="x", route="yolo"))
        self.tree.poll()
        real = open
        opened = []

        def spy(p, *a, **k):
            opened.append(p)
            return real(p, *a, **k)

        with mock.patch("builtins.open", spy):
            self.assertFalse(self.tree.poll())
        self.assertEqual(opened, [])

    def test_only_appended_bytes_are_read(self):
        self.add(self.mine, _row(kind="tool_route", tool="x", route="yolo"))
        self.tree.poll()
        self.add(self.mine, _row(kind="tool_route", tool="y", route="yolo"))
        self.assertTrue(self.tree.poll())
        self.assertEqual([u.tool for u in self.tree.unasked], ["y", "x"])

    def test_a_torn_line_waits_for_its_end(self):
        line = _row(kind="tool_route", tool="z", route="session")
        self.add(self.mine, line[:10])
        self.tree.poll()
        self.assertEqual(self.tree.unasked, [])
        self.add(self.mine, line[10:])
        self.tree.poll()
        self.assertEqual([u.route for u in self.tree.unasked], ["session"])

    def test_a_missing_file_is_nothing(self):
        self.kid.unlink()
        self.assertFalse(self.tree.poll())

    def test_capped(self):
        rows = "".join(
            _row(kind="tool_route", tool=f"t{i}", route="yolo")
            for i in range(self.tt.UNASKED_MAX + 5)
        )
        self.add(self.mine, rows)
        self.tree.poll()
        self.assertEqual(len(self.tree.unasked), self.tt.UNASKED_MAX)
        self.assertEqual(self.tree.unasked_total, self.tt.UNASKED_MAX + 5)


if __name__ == "__main__":
    unittest.main()
