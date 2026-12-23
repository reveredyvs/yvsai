"""subagent_wait: a parent waits instead of polling."""

from __future__ import annotations

import inspect
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

# Every spawn carries the four parts the brief requires.
BRIEF = {
    "role": "a careful engineer on this repository",
    "done_when": "the goal is met",
    "report": "the outcome in a line",
}


class _Home(unittest.TestCase):
    def setUp(self):
        import importlib

        from yvsai import paths

        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        prev = os.environ.get("YVSAI_HOME")
        os.environ["YVSAI_HOME"] = self.tmp.name
        self.addCleanup(
            lambda: (
                os.environ.__setitem__("YVSAI_HOME", prev)
                if prev
                else os.environ.pop("YVSAI_HOME", None)
            )
        )
        importlib.reload(paths)
        from yvsai.core import agents

        importlib.reload(agents)
        from yvsai.tools import agent as agent_tools

        importlib.reload(agent_tools)
        self.a = agents
        self.t = agent_tools
        self.addCleanup(agents.set_self, agents.me())
        self.root = agents.create(goal="root", depth=0)
        agents.set_self(self.root)
        self.kid = agents.create(
            goal="scout", name="scout", parent=self.root.id, depth=1
        )
        self.other = agents.create(
            goal="b", name="b", parent=self.root.id, depth=1
        )
        for s in (self.kid, self.other):
            agents.write_status(s.id, state="working")
        self.wait = agent_tools.AgentWait()
        # Half a second per poll is right for a user and slow for a
        # suite.
        self.addCleanup(
            setattr, agent_tools.AgentWait, "poll", agent_tools.AgentWait.poll
        )
        agent_tools.AgentWait.poll = 0.02

    def _report(self, who, text="found it", **meta):
        self.a.send(who.id, self.root.id, text, meta=meta or None)


class ItIsOfferedBesideSpawn(_Home):
    def _names(self, depth):
        return {t.name for t in self.t.agent_tools(depth)}

    def test_the_root_has_it(self):
        self.assertIn("subagent_wait", self._names(0))

    def test_at_the_floor_it_is_withheld_with_spawn(self):
        self.assertNotIn("subagent_wait", self._names(2))

    def test_it_is_in_the_kit_core(self):
        from yvsai.tools.registry import KIT_CORE

        self.assertIn("subagent_wait", KIT_CORE)


class AReportComesBackInItsEnvelope(_Home):
    def test_the_report_and_its_attributes(self):
        self._report(
            self.kid, "found it", status="done", calls=3, elapsed="4s", files=0
        )
        out = self.wait.run(names=["scout"], timeout=5)
        self.assertIn("found it", out)
        self.assertIn('status="done"', out)
        self.assertIn('calls="3"', out)
        self.assertIn("<agent_message_", out)

    def test_it_returns_as_soon_as_all_named_have_reported(self):
        self._report(self.kid)
        t0 = time.monotonic()
        self.wait.run(names=["scout"], timeout=30)
        self.assertLess(time.monotonic() - t0, 2.0)

    def test_empty_names_means_every_running_child(self):
        self._report(self.kid)
        self._report(self.other, "b done")
        out = self.wait.run(timeout=5)
        self.assertIn("found it", out)
        self.assertIn("b done", out)

    def test_first_returns_on_the_first_report(self):
        self._report(self.kid)
        out = self.wait.run(timeout=5, first=True)
        self.assertIn("found it", out)
        self.assertIn("still running", out)
        self.assertIn("b", out)

    def test_two_reports_from_one_child_both_arrive(self):
        self._report(self.kid, "first: found it", status="done")
        self._report(self.kid, "second: and the reason", status="reply")
        out = self.wait.run(names=["scout"], timeout=5)
        self.assertIn("first: found it", out)
        self.assertIn("second: and the reason", out)

    def test_the_row_carries_the_report_for_the_person(self):
        # The drain's screen row does not fire for a wait-taken report,
        # so the tool's own view has to show it
        self._report(self.kid, "found the parser", status="done", calls=3)
        out = self.wait.run(names=["scout"], timeout=5)
        view = self.wait.view({"names": ["scout"]}, out)
        self.assertEqual(view["summary"], "reported")
        (rep,) = view["reports"]
        self.assertEqual(
            (rep["who"], rep["status"], rep["calls"]), ("scout", "done", "3")
        )
        self.assertIn("found the parser", rep["text"])
        self.assertNotIn("<agent_message_", rep["text"])
        self.assertNotIn("not from the user", rep["text"])

    def test_another_senders_report_is_left_for_the_drain(self):
        self._report(self.kid)
        self._report(self.other, "b done")
        self.wait.run(names=["scout"], timeout=5)
        left = self.a.take_inbox(self.root.id)
        self.assertEqual([r["text"] for r in left], ["b done"])


class TheThreeWaysOut(_Home):
    def test_the_timeout_names_who_is_still_running(self):
        out = self.wait.run(names=["scout"], timeout=1)
        self.assertIn("still running", out)
        self.assertIn("scout", out)
        self.assertIn("arrive as messages", out)
        view = self.wait.view({"names": ["scout"]}, out)
        self.assertEqual(view["summary"], "timed out · 1 running")
        self.assertIn("scout  still running", view["items"])

    def test_abort_ends_it_as_interrupted(self):
        threading.Timer(0.1, self.t.AgentWait.abort).start()
        t0 = time.monotonic()
        out = self.wait.run(names=["scout"], timeout=30)
        self.assertLess(time.monotonic() - t0, 5.0)
        self.assertIn("interrupted", out)

    def test_detach_ends_it_as_detached(self):
        threading.Timer(0.1, self.t.AgentWait.detach).start()
        out = self.wait.run(names=["scout"], timeout=30)
        self.assertIn("detached", out)

    def test_abort_with_nothing_waiting_is_inert(self):
        self.t.AgentWait.abort()
        self.assertFalse(self.t.AgentWait.waiting())
        self._report(self.kid)
        self.assertIn("found it", self.wait.run(names=["scout"], timeout=5))

    def test_a_dead_child_without_a_report_is_said(self):
        self.a.write_status(self.kid.id, state="died", error="boom")
        out = self.wait.run(names=["scout"], timeout=5)
        self.assertIn("died", out)
        self.assertIn("without a report", out)
        self.assertIn(str(self.a.log_file(self.kid.id)), out)


class TheEdgesAreKept(_Home):
    def test_a_stranger_is_refused(self):
        out = self.wait.run(names=["nobody"], timeout=1)
        self.assertTrue(out.startswith("error"))
        self.assertIn("not one of your subagents", out)

    def test_no_children_says_so(self):
        for s in (self.kid, self.other):
            self.a.write_status(s.id, state="finished")
        out = self.wait.run(timeout=1)
        self.assertIn("no subagents running", out)

    def test_the_ceiling_bounds_the_timeout(self):
        self.assertEqual(self.t.AgentWait.bound(999999), self.t.WAIT_CEILING)
        self.assertEqual(self.t.AgentWait.bound("x"), self.t.WAIT_DEFAULT)


class TheKeysReachIt(unittest.TestCase):
    def test_esc_aborts_the_wait_beside_the_command(self):
        from yvsai.app import Repl

        src = inspect.getsource(Repl._on_interrupt)
        self.assertIn("Command.abort_running()", src)
        self.assertIn("AgentWait.abort()", src)

    def test_ctrl_b_detaches_the_wait_before_saying_nothing_runs(self):
        from yvsai.core import background

        src = inspect.getsource(background.on_background)
        self.assertLess(
            src.index("AgentWait.waiting()"), src.index("nothing running")
        )


class TheNotesPointAtIt(_Home):
    def test_the_spawn_note_names_wait_before_status(self):
        note = self.t.spawn_note("scout", "abcd", "look around")
        self.assertIn("subagent_wait", note)
        self.assertLess(
            note.index("subagent_wait"), note.index("subagent_status")
        )

    def test_status_says_it_is_not_for_waiting(self):
        desc = self.t.AgentStatus().description
        self.assertIn("subagent_wait", desc)


class TheAccessIsChosenAtSpawn(_Home):
    """Of the 33 children spawned since the role existed 24 were readers, and
    the refusals they met were mostly reads the door misjudged."""

    def setUp(self):
        super().setUp()
        self.launched = []
        self.a.launch = lambda spec: (
            self.launched.append(spec.id)
            or self.a.write_status(spec.id, state="idle")
        )

    def spec(self):
        return self.a.read_spec(self.launched[-1])

    def test_write_is_the_default(self):
        self.t.AgentSpawn().run(**BRIEF, goal="fix the parser")
        self.assertEqual(self.spec().access, "write")

    def test_read_is_asked_for(self):
        self.t.AgentSpawn().run(
            **BRIEF, goal="look around the tree", access="read"
        )
        self.assertEqual(self.spec().access, "read")

    def test_the_old_spelling_is_refused_through_the_door(self):
        """A model that learnt `role='read'` from an earlier schema is refused,
        never given a writer."""
        from yvsai.tools.registry import registry

        tool = self.t.AgentSpawn()
        prev = registry.tools.get(tool.name)
        registry.add_tool(tool)
        self.addCleanup(
            lambda: (
                registry.tools.__setitem__(tool.name, prev)
                if prev is not None
                else registry.tools.pop(tool.name, None)
            )
        )
        args = {**BRIEF, "goal": "look around", "role": "read"}
        out = registry.dispatch(tool.name, args)
        self.assertIn("access='read'", out)
        self.assertEqual(self.launched, [])

    def test_an_access_that_is_neither_is_refused(self):
        out = self.t.AgentSpawn().run(**BRIEF, goal="look", access="readonly")
        self.assertTrue(out.startswith("error:"), out)
        self.assertIn("'write' or 'read'", out)
        self.assertEqual(self.launched, [])

    def _as_reader(self):
        reader = self.a.read_spec(self.kid.id)
        reader.access = "read"
        self.a.set_self(reader)

    def test_a_reader_cannot_start_a_writer(self):
        self._as_reader()
        out = self.t.AgentSpawn().run(
            **BRIEF, goal="change things", access="write"
        )
        self.assertTrue(out.startswith("BLOCKED"), out)
        self.assertIn("reads only", out)
        self.assertEqual(self.launched, [])

    def test_a_reader_asking_for_nothing_starts_a_reader(self):
        self._as_reader()
        self.t.AgentSpawn().run(**BRIEF, goal="look deeper")
        self.assertEqual(self.spec().access, "read")

    def test_the_spawn_tool_says_the_default(self):
        tool = self.t.AgentSpawn()
        d = tool.description.lower()
        self.assertIn("writes by default", d)
        self.assertIn("access='read'", d)
        self.assertIn("subagent_wait", d)
        props = tool.parameters["properties"]
        self.assertEqual(props["access"]["enum"], ["write", "read"])
        # `role` is the persona now, never the door's field.
        self.assertNotIn("enum", props["role"])


if __name__ == "__main__":
    unittest.main()
