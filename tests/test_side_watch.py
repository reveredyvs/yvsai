"""Watching an agent from the side column."""

from __future__ import annotations

import importlib
import json
import os
import shutil
import tempfile
import threading
import time
import unittest
from pathlib import Path

from tests import sandbox_home


class _Tree(unittest.TestCase):
    def setUp(self):
        from yvsai import paths

        home = Path(tempfile.mkdtemp(prefix="yvsai-watch-"))
        self.addCleanup(shutil.rmtree, home, ignore_errors=True)
        sandbox_home(self, home)
        importlib.reload(paths)
        from yvsai.core import agents
        from yvsai.ui import sidebar, sidewatch, theme

        self.a, self.sidebar, self.sw = agents, sidebar, sidewatch
        self.addCleanup(agents.set_self, agents.me())
        self.root = agents.create(goal="root", depth=0, parent_pid=os.getpid())
        agents.set_self(self.root)
        self.kid = agents.create(
            goal="find where the column draws its sections",
            name="scout",
            parent=self.root.id,
            depth=1,
            parent_pid=os.getpid(),
            role="a reader",
            access="read",
            agent_type="explorer",
            model="m-small",
        )
        agents.write_status(self.kid.id, state="working", pid=os.getpid())
        self.other = agents.create(
            goal="g2",
            name="twig",
            parent=self.root.id,
            depth=1,
            parent_pid=os.getpid(),
        )
        agents.write_status(self.other.id, state="working", pid=os.getpid())

        look = theme.get("fool", "night")

        class Sc:
            theme = look
            slots = {"over": []}

            def width(self):
                return 140

            def height(self):
                return 40

            def invalidate(self):
                pass

        self.side = sidebar.Sidebar()
        self.side.screen = Sc()
        now = time.time()
        self.side.show(
            sidebar.Snapshot(
                agents=[
                    sidebar.Agent(
                        "scout", "working", now - 30, 1, id=self.kid.id
                    ),
                    sidebar.Agent(
                        "twig", "working", now - 9, 1, id=self.other.id
                    ),
                ]
            )
        )

    def trace(self, *rows):
        with open(self.a.trace_file(self.kid.id), "a") as f:
            for r in rows:
                f.write(json.dumps({"t": time.time(), **r}) + "\n")

    def calls(self):
        self.trace(
            {
                "kind": "tool_run",
                "tool": "grep",
                "call_id": "c1",
                "args": {"pattern": "def _full"},
                "doing": "Finding where the column lays out its sections",
            },
            {
                "kind": "tool_result",
                "tool": "grep",
                "call_id": "c1",
                "ok": True,
                "summary": "3 matches in 1 file",
                "elapsed": "0.1s",
            },
            {
                "kind": "tool_run",
                "tool": "read_file",
                "call_id": "c2",
                "args": {"path": "src/yvsai/ui/sidebar.py"},
                "doing": "Finding where the column lays out its sections",
            },
            {
                "kind": "tool_result",
                "tool": "read_file",
                "call_id": "c2",
                "ok": False,
                "summary": "not found",
            },
            {
                "kind": "tool_run",
                "tool": "grep",
                "call_id": "c3",
                "args": {"pattern": "_Rows"},
                "doing": "Checking how a section counts what it held back",
            },
        )

    def text(self, w=None):
        w = w or 76
        rows = self.side.watch.lines(w, 40, time.time())
        return "\n".join("".join(t for _s, t in r) for r in rows)


class TheView(_Tree):
    def setUp(self):
        super().setUp()
        self.calls()
        self.side.open_watch(f"agent:{self.kid.id}")
        # Opening reads once on a thread of its own, which would otherwise take
        # the news a test writes before the test's own poll does.
        for t in threading.enumerate():
            if t.name == "side-watch":
                t.join(10)
        self.side.watch.poll()

    def test_the_head_says_who_and_what_it_spent(self):
        t = self.text()
        for w in (
            "scout",
            "explorer",
            "m-small",
            "reads only",
            "watch only",
            "3 calls",
            "1 ✗",
            "agent 1 of 2",
        ):
            self.assertIn(w, t)

    def test_the_goal(self):
        self.assertIn("find where the column draws", self.text())

    def test_calls_under_their_step_with_what_came_back(self):
        t = self.text()
        self.assertEqual(t.count("Finding where the column lays out"), 1)
        self.assertIn("3 matches in 1 file", t)
        self.assertIn("not found", t)
        self.assertLess(t.index("Finding where"), t.index("Checking how"))

    def test_the_call_in_flight(self):
        t = self.text()
        line = next(ln for ln in t.splitlines() if "_Rows" in ln)
        self.assertIn("↳", line)

    def test_a_new_call_is_read_on_the_next_poll(self):
        self.trace(
            {
                "kind": "tool_result",
                "tool": "grep",
                "call_id": "c3",
                "ok": True,
                "summary": "9 matches",
            }
        )
        self.assertTrue(self.side.watch.poll())
        self.assertIn("9 matches", self.text())
        self.assertFalse(self.side.watch.poll(), "nothing moved")

    def test_left_right_go_to_the_other_agents(self):
        self.side.watch.other(1)
        self.assertEqual(self.side.watch.agent_id, self.other.id)
        self.assertIn("twig", self.text())
        self.side.watch.other(1)
        self.assertEqual(self.side.watch.agent_id, self.kid.id)

    def test_esc_closes_and_the_width_comes_back(self):
        self.assertEqual(self.side.width(140), 77)
        self.side.close_watch()
        self.assertIsNone(self.side.watch)
        self.assertEqual(self.side.width(140), self.sidebar.full_width(140))

    def test_every_row_fits(self):
        from yvsai.ui import render

        for w in (40, 76):
            for r in self.side.watch.lines(w, 40, time.time()):
                self.assertEqual(sum(render.visible_len(x) for _s, x in r), w)
                self.assertFalse(any("\x1b" in x for _s, x in r))


class TheWidth(_Tree):
    def test_the_transcript_keeps_forty_eight(self):
        self.side.open_watch(f"agent:{self.kid.id}")
        self.assertEqual(self.side.width(140), 77)
        self.assertEqual(self.side.width(115), 115 * 55 // 100)
        self.assertGreaterEqual(115 - self.side.width(115), 48)

    def test_a_strangers_trace_is_not_text(self):
        self.trace(
            {
                "kind": "tool_run",
                "tool": "bash",
                "call_id": "x",
                "args": {"command": "echo hi"},
                "doing": "\x1b]0;owned\x07 steal the title",
            }
        )
        self.side.open_watch(f"agent:{self.kid.id}")
        self.side.watch.poll()
        self.assertNotIn("\x1b", self.text())


class ALongTrace(_Tree):
    def test_calls_past_the_boards_tail_are_still_read(self):
        """The board reads 64 KB of a trace for its twelve calls; the watch
        keeps 200 and reads `WATCH_TAIL`."""
        self.calls()
        pad = "x" * 2000
        self.trace(*[{"kind": "turn_note", "note": pad} for _ in range(50)])
        self.side.open_watch(f"agent:{self.kid.id}")
        self.side.watch.poll()
        self.assertIn("3 matches in 1 file", self.text())


class Narrow(_Tree):
    def test_below_full_at_it_stands_in_for_the_transcript(self):
        self.side.screen.width = lambda: 100
        self.side.open_watch(f"agent:{self.kid.id}")
        over = self.side.screen.slots["over"]
        self.assertIs(over[-1], self.side.watch)
        self.assertTrue(over[-1].takes_keys)
        over[-1].escape()
        self.assertEqual(over, [])
        self.assertIsNone(self.side.watch)


class ARun(_Tree):
    def setUp(self):
        super().setUp()
        self.calls()
        snap = self.side.snap
        snap.flows = [
            self.sidebar.Flow(
                "review",
                "running",
                phase="Verify",
                started=time.time() - 40,
                phases=["Scan", "Verify", "Report"],
                seen=["Scan", "Verify"],
                agents=[
                    self.sidebar.FlowAgent(
                        "verify a",
                        "working",
                        "Grep x",
                        "Verify",
                        id=self.kid.id,
                    ),
                    self.sidebar.FlowAgent(
                        "verify b", "working", "", "Verify", id=self.other.id
                    ),
                ],
            )
        ]
        self.side.open_watch("run:review")

    def test_the_track_and_the_phases_agents(self):
        t = self.text()
        self.assertIn("review", t)
        self.assertIn("Verify ◍", t)
        self.assertIn("verify a", t)
        self.assertIn("verify b", t)

    def test_enter_watches_one_and_esc_comes_back_to_the_run(self):
        self.side.watch.enter()
        w = self.side.watch
        self.assertEqual((w.kind, w.agent_id), ("agent", self.kid.id))
        w.poll()
        self.assertIn("scout", self.text())
        self.assertFalse(w.escape())
        self.assertEqual(self.side.watch.kind, "run")
        self.assertTrue(self.side.watch.escape())
        self.assertIsNone(self.side.watch)


class TheWatcherPassReads(unittest.TestCase):
    def test_the_agent_watchers_pass_refreshes_the_column(self):
        from yvsai import app as A

        seen = []

        class Fake:
            screen = None

            def _side_refresh(self, throttle=False):
                seen.append(throttle)

        A.Repl._agents_ticked(Fake())
        self.assertEqual(seen, [True])


if __name__ == "__main__":
    unittest.main()
