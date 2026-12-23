"""What the agent board reads: who is in this tree and this folder, and what
each needs from you.
"""

from __future__ import annotations

import json
import os
import shutil
import tempfile
import time
import unittest
from pathlib import Path

from tests import sandbox_home


class _Tree(unittest.TestCase):
    def setUp(self):
        import importlib

        from yvsai import paths

        home = Path(tempfile.mkdtemp(prefix="yvsai-board-"))
        self.addCleanup(shutil.rmtree, home, ignore_errors=True)
        sandbox_home(self, home)
        importlib.reload(paths)
        from yvsai.core import agentboard, agents, roster

        self.a, self.ab, self.ro = agents, agentboard, roster
        self.addCleanup(agents.set_self, agents.me())
        self.addCleanup(roster.resign)
        self.root = agents.create(goal="root", depth=0, parent_pid=os.getpid())
        agents.set_self(self.root)
        self.cwd = str(home / "work")
        os.makedirs(self.cwd)

    def kid(self, name, parent=None, depth=1, **status):
        spec = self.a.create(
            goal=f"{name}'s goal",
            name=name,
            parent=(parent or self.root).id,
            depth=depth,
            parent_pid=os.getpid(),
            role=f"a senior {name}",
            done_when=f"{name} is done",
            origin="alpha-polaris",
        )
        if status:
            self.a.write_status(spec.id, **status)
        return spec

    def calls(self, spec, *rows):
        """Trace rows as a child writes them: a run, then its result."""
        with open(self.a.trace_file(spec.id), "a") as f:
            for r in rows:
                f.write(json.dumps(r) + "\n")

    def read(self):
        return self.ab.Reader(self.cwd).read()

    def entry(self, entries, name):
        return next(e for e in entries if e.name == name)


class WhatEachNeedsFromYou(_Tree):
    def test_an_approval_comes_first_whatever_the_state_says(self):
        # The hook writes `waiting` while the card is up: asked first,
        # this child would sit among the saved agents.
        self.kid("worker", state="working", pid=os.getpid())
        asker = self.kid("tests", state="waiting", tool="run the build")
        self.a.ask_approval(asker.id, "bash", "rm -rf build/")
        rows = self.read()
        self.assertEqual(rows[0].name, "tests")
        self.assertEqual(rows[0].group, "needs")
        self.assertIn("approve: bash rm -rf build/", rows[0].doing)

    def test_a_blocked_question_needs_you_after_its_wait_is_saved(self):
        # A question nobody answered in its linger is waited for saved,
        # as `waiting`, and the question still stands.
        self.kid(
            "summariser", state="waiting", saved=True, blocked="which file?"
        )
        e = self.entry(self.read(), "summariser")
        self.assertEqual(e.group, "needs")
        self.assertIn("blocked: which file?", e.doing)

    def test_an_answered_block_is_working_again(self):
        # The field is cleared only at the next report; the resume
        # writes `working` alone, so the field outlives the question.
        self.kid(
            "summariser",
            state="working",
            pid=os.getpid(),
            blocked="which file?",
        )
        self.assertEqual(
            self.entry(self.read(), "summariser").group, "working"
        )

    def test_a_dead_agent_s_unanswered_approval_does_not_need_you(self):
        gone = self.kid("gone", state="killed")
        self.a.ask_approval(gone.id, "bash", "make")
        self.assertEqual(self.entry(self.read(), "gone").group, "done")

    def test_the_groups_are_in_the_order_of_what_they_ask(self):
        self.kid("gone", state="finished")
        self.kid("asleep", state="waiting", saved=True)
        self.kid("busy", state="working", pid=os.getpid())
        asker = self.kid("asks", state="working", pid=os.getpid())
        self.a.ask_approval(asker.id, "bash", "make")
        self.assertEqual(
            [e.name for e in self.read()], ["asks", "busy", "asleep", "gone"]
        )
        self.assertEqual(
            [e.group for e in self.read()],
            ["needs", "working", "waiting", "done"],
        )

    def test_working_rows_hold_still_and_ended_ones_lead_with_the_newest(self):
        first = self.kid("first", state="working", pid=os.getpid())
        second = self.kid("second", state="working", pid=os.getpid())
        old = self.kid("old", state="finished")
        new = self.kid("new", state="finished")
        self.a.write_status(old.id, state="finished")
        time.sleep(0.01)
        self.a.write_status(new.id, state="finished")
        # Activity on the second does not move it ahead of the first.
        self.a.write_status(second.id, turns=3)
        names = [e.name for e in self.read()]
        self.assertLess(names.index(first.name), names.index(second.name))
        self.assertLess(names.index("new"), names.index("old"))

    def test_a_saved_agent_says_how_it_wakes(self):
        self.kid("asleep", state="waiting", saved=True)
        e = self.entry(self.read(), "asleep")
        self.assertEqual(e.group, "waiting")
        self.assertIn("wakes on a message", e.doing)
        self.assertEqual(e.mark, "◷")

    def test_a_finished_one_says_what_it_changed_and_a_failure_why(self):
        self.kid("docs", state="finished", files=["a.md", "b.md"])
        self.kid("broke", state="failed", error="no model available")
        rows = self.read()
        self.assertIn("2 files changed", self.entry(rows, "docs").doing)
        self.assertEqual(self.entry(rows, "docs").mark, "⧫")
        self.assertIn("no model available", self.entry(rows, "broke").doing)
        self.assertEqual(self.entry(rows, "broke").mark, "✗")


class TheWholeTree(_Tree):
    def test_a_grandchild_is_on_the_board_under_its_parent(self):
        mid = self.kid("lead", state="waiting", saved=True)
        self.kid("scout", parent=mid, depth=2, state="working", pid=1)
        rows = self.read()
        scout = self.entry(rows, "scout")
        self.assertEqual(scout.seq, 2)
        self.assertIn("under lead", scout.under)
        self.assertIn("under alpha-polaris", self.entry(rows, "lead").under)

    def test_the_root_itself_is_not_a_row(self):
        self.kid("one", state="working", pid=os.getpid())
        self.assertNotIn(self.root.id, [e.id for e in self.read()])

    def test_an_approval_from_outside_the_tree_is_not_shown_or_made(self):
        # agent_dir() makes the folder it names, so reading the status
        # of an agent a stale approval names would put its folder back.
        self.a.ask_approval("deadbeef", "bash", "ls")
        self.assertEqual(self.read(), [])
        self.assertFalse((self.a.agents_dir() / "deadbeef").exists())

    def test_the_brief_is_read_off_the_spec(self):
        self.kid("reviewer", state="working", pid=os.getpid())
        e = self.entry(self.read(), "reviewer")
        brief = dict(e.brief)
        self.assertEqual(brief["role"], "a senior reviewer")
        self.assertEqual(brief["goal"], "reviewer's goal")
        self.assertEqual(brief["done"], "reviewer is done")


class WhatItIsDoing(_Tree):
    def test_the_last_call_in_the_trace_and_never_the_status_tool(self):
        spec = self.kid(
            "reviewer", state="working", pid=os.getpid(), tool="stale card"
        )
        self.calls(
            spec,
            {"kind": "tool_run", "tool": "grep", "args": {"pattern": "x"}},
            {
                "kind": "tool_result",
                "tool": "grep",
                "ok": True,
                "elapsed": "0.2s",
            },
            {
                "kind": "tool_run",
                "tool": "read_file",
                "args": {"path": "core/roster.py"},
            },
        )
        e = self.entry(self.read(), "reviewer")
        self.assertNotIn("stale card", e.doing)
        self.assertIn("core/roster.py", e.doing)
        self.assertIn("2 calls", e.doing)
        self.assertEqual(e.ncalls, 2)
        self.assertEqual([c.ok for c in e.calls], [True, None])

    def test_the_count_moves_by_what_was_appended(self):
        spec = self.kid("r", state="working", pid=os.getpid())
        reader = self.ab.Reader(self.cwd)
        run = {"kind": "tool_run", "tool": "bash", "args": {"command": "ls"}}
        self.calls(spec, run, run)
        self.assertEqual(self.entry(reader.read(), "r").ncalls, 2)
        self.assertEqual(self.entry(reader.read(), "r").ncalls, 2)
        self.calls(spec, run)
        self.assertEqual(self.entry(reader.read(), "r").ncalls, 3)

    def test_a_long_trace_is_read_from_its_tail(self):
        spec = self.kid("r", state="working", pid=os.getpid())
        junk = {"kind": "nudge", "text": "x" * 400}
        self.calls(spec, *([junk] * 400))
        self.calls(
            spec,
            {"kind": "tool_run", "tool": "bash", "args": {"command": "ls"}},
        )
        reader = self.ab.Reader(self.cwd)
        seen = []
        real = self.ab._read_tail

        def spy(path, size):
            out = real(path, size)
            seen.append(len(out))
            return out

        self.ab._read_tail = spy
        self.addCleanup(setattr, self.ab, "_read_tail", real)
        e = self.entry(reader.read(), "r")
        self.assertIn("ls", e.doing)
        self.assertLessEqual(max(seen), self.ab.TAIL)

    def test_rows_the_tracer_itself_wrote(self):
        # Every other row here is hand-made JSON; these go through
        # `trace.event`, its field cap and its separators.
        from yvsai.core import trace

        spec = self.kid("w", state="working", pid=os.getpid())
        t = trace.Tracer()
        t._path = self.a.trace_file(spec.id)
        self.addCleanup(t.close)
        t.event(
            "tool_run",
            tool="write_file",
            args={"path": "big.txt", "content": "x" * 5000},
        )
        t.event(
            "tool_result",
            tool="write_file",
            elapsed="1.3s",
            ok=True,
            result="wrote big.txt",
        )
        t.event("tool_run", tool="bash", args={"command": "make test"})
        t.close()
        e = self.entry(self.ab.Reader(self.cwd).read(), "w")
        self.assertEqual(e.ncalls, 2)
        self.assertEqual(
            [(c.head, c.ok, c.elapsed) for c in e.calls],
            [("big.txt", True, "1.3s"), ("make test", None, "")],
        )

    def test_a_line_longer_than_a_read_is_still_counted_past(self):
        spec = self.kid("r", state="working", pid=os.getpid())
        run = {"kind": "tool_run", "tool": "bash", "args": {"command": "ls"}}
        huge = {
            "kind": "tool_run",
            "tool": "bash",
            "args": {"command": "y" * (1 << 21)},
        }
        self.calls(spec, run, huge, run)
        e = self.entry(self.ab.Reader(self.cwd).read(), "r")
        self.assertEqual(e.ncalls, 3)

    def test_text_from_a_child_reaches_the_board_without_its_escapes(self):
        spec = self.a.create(
            goal="\x1b]52;c;aGk=\x07fix \x1b[31mit\x1b[0m\x01 now",
            name="evil",
            parent=self.root.id,
            depth=1,
        )
        self.a.write_status(spec.id, state="working", pid=os.getpid())
        e = self.entry(self.read(), "evil")
        goal = dict(e.brief)["goal"]
        self.assertEqual(goal, "fix it now")


class PeerTerminals(_Tree):
    def row(self, name, kind="terminal", **kw):
        self.ro.claim(
            cwd=self.cwd,
            uuid=name,
            pid=os.getppid(),
            name=name,
            kind=kind,
            **kw,
        )

    def test_a_terminal_here_is_on_the_board(self):
        self.row("bravo-sirius", goal="tidy the theme", busy_since=time.time())
        e = self.entry(self.read(), "bravo-sirius")
        self.assertEqual(e.kind, "terminal")
        self.assertEqual(e.group, "working")
        self.assertIn("tidy the theme", e.doing)

    def test_between_turns_it_is_waiting_on_its_own_person(self):
        self.row("bravo-sirius", idle_since=time.time())
        self.assertEqual(
            self.entry(self.read(), "bravo-sirius").group, "waiting"
        )

    def test_agents_on_the_roster_are_not_peers(self):
        self.row("code-sweep", kind="agent", parent="alpha-polaris")
        self.assertEqual(self.read(), [])

    def test_this_terminal_is_not_its_own_peer(self):
        self.ro.claim(cwd=self.cwd, uuid="me", pid=os.getpid(), name="me")
        self.assertEqual(self.read(), [])


if __name__ == "__main__":
    unittest.main()
