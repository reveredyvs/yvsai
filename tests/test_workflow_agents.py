"""A workflow's `agent()` is a subagent of this tree."""

from __future__ import annotations

import importlib
import os
import shutil
import tempfile
import threading
import time
import unittest
from unittest import mock


class _Home(unittest.TestCase):
    def setUp(self):
        from yvsai import paths

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        p = mock.patch.dict(os.environ, {"YVSAI_HOME": tmp.name})
        p.start()
        self.addCleanup(p.stop)
        importlib.reload(paths)
        from yvsai.core import agents

        importlib.reload(agents)
        from yvsai.tools import agent as agent_tools

        importlib.reload(agent_tools)
        self.a = agents
        self.addCleanup(agents.set_self, agents.me())
        self.root = agents.create(goal="root", depth=0)
        agents.set_self(self.root)
        self.replies = lambda spec, n, inbox: f"done: {spec.goal}"
        self.launched: list = []
        self.asked: dict[str, int] = {}
        real_launch = agents.launch
        self.addCleanup(setattr, agents, "launch", real_launch)
        agents.launch = self.fake_launch

    def fake_launch(self, spec, relaunch=False):
        self.launched.append((spec.id, relaunch))
        self.a.write_status(spec.id, state="working", pid=os.getpid())

        def child():
            try:
                answer()
            except Exception:  # noqa: BLE001
                pass

        def answer():
            time.sleep(0.05)
            inbox = self.a.take_inbox(spec.id) if relaunch else []
            n = self.asked.get(spec.id, 0) + 1
            self.asked[spec.id] = n
            text = self.replies(spec, n, inbox)
            if text is None:
                self.a.write_status(spec.id, state="died", pid=0)
                return
            st = self.a.read_status(spec.id)
            if st.get("state") == "killed":
                return
            self.a.send(
                spec.id,
                self.root.id,
                text,
                meta={"status": "done", "then": "waiting"},
            )
            self.a.write_status(spec.id, state="waiting", saved=True, pid=0)

        threading.Thread(target=child, daemon=True).start()

    def host(self, **kw):
        from yvsai.core import workflow_agents

        events: list = []
        h = workflow_agents.SubagentHost(
            "acme:audit", on_event=lambda *e: events.append(e), poll=0.02, **kw
        )
        return h, events

    def spec_of(self, n=-1):
        return self.a.read_spec(self.launched[n][0])


class TheAgentIsASubagent(_Home):
    def test_a_prompt_is_a_brief_and_the_report_is_the_value(self):
        h, events = self.host()
        got = h.agent("count the routes", {"label": "count"})
        self.assertEqual(got, "done: count the routes")
        spec = self.spec_of()
        self.assertEqual(spec.parent, self.root.id)
        self.assertEqual(spec.goal, "count the routes")
        self.assertEqual(spec.access, "write")
        self.assertIn("acme:audit", spec.role)
        self.assertIn("not typed by the person", spec.context)
        self.assertTrue(spec.done_when and spec.report)
        self.assertTrue(self.a.read_status(spec.id).get("finish"))
        kinds = [(e[0], e[2]) for e in events if e[0] == "agent"]
        self.assertEqual(kinds, [("agent", "started"), ("agent", "reported")])

    def test_an_agent_type_and_a_model_are_the_spawns(self):
        h, _ = self.host()
        h.agent("look", {"agentType": "explorer"})
        spec = self.spec_of()
        self.assertEqual(spec.agent_type, "explorer")
        self.assertEqual(spec.access, "read")

    def test_an_unknown_type_is_a_refusal(self):
        from yvsai.core import workflow

        h, _ = self.host()
        with self.assertRaises(workflow.AgentRefused) as got:
            h.agent("look", {"agentType": "nobody"})
        self.assertIn("no agent type", str(got.exception))
        self.assertEqual(self.launched, [])

    def test_plan_mode_refuses_before_anything_starts(self):
        from yvsai.core import workflow
        from yvsai.tools.permissions import approvals

        prev = approvals.session_mode
        self.addCleanup(setattr, approvals, "session_mode", prev)
        approvals.session_mode = "plan"
        h, _ = self.host()
        with self.assertRaises(workflow.AgentRefused) as got:
            h.agent("fix it", {})
        self.assertIn("plan mode", str(got.exception))
        self.assertEqual(self.launched, [])

    def test_a_child_that_dies_with_no_report_is_null(self):
        self.replies = lambda spec, n, inbox: None
        h, events = self.host()
        self.assertIsNone(h.agent("x", {}))
        self.assertIn("failed", [e[2] for e in events if e[0] == "agent"])

    def test_every_report_is_traced(self):
        from yvsai.core import trace

        rows = []
        with mock.patch.object(
            trace, "event", lambda k, **f: rows.append((k, f))
        ):
            h, _ = self.host()
            h.agent("count", {"label": "c"})
        got = [f for k, f in rows if k == "workflow_agent"]
        self.assertEqual(len(got), 1)
        self.assertEqual(got[0]["workflow"], "acme:audit")
        self.assertEqual(got[0]["report"], "done: count")
        self.assertEqual(got[0]["status"], "reported")


class TheSchema(_Home):
    SCHEMA = {
        "type": "object",
        "required": ["files"],
        "properties": {
            "files": {"type": "array", "items": {"type": "string"}}
        },
    }

    def test_the_child_is_asked_for_json_and_an_object_comes_back(self):
        self.replies = lambda spec, n, inbox: (
            '```json\n{"files": ["a.ts", "b.ts"]}\n```'
        )
        h, _ = self.host()
        got = h.agent("list", {"schema": self.SCHEMA})
        self.assertEqual(got, {"files": ["a.ts", "b.ts"]})
        self.assertIn('"files"', self.spec_of().report)

    def test_a_miss_is_told_to_the_child_and_asked_again(self):
        def replies(spec, n, inbox):
            if n == 1:
                return '{"files": "a.ts"}'
            self.told = " ".join(str(r.get("text")) for r in inbox)
            return '{"files": ["a.ts"]}'

        self.replies = replies
        h, _ = self.host()
        got = h.agent("list", {"schema": self.SCHEMA})
        self.assertEqual(got, {"files": ["a.ts"]})
        self.assertIn("files", self.told)
        self.assertIn("array", self.told)
        self.assertEqual([r for _, r in self.launched], [False, True])

    def test_a_miss_every_time_fails_the_call_naming_why(self):
        from yvsai.core import workflow

        self.replies = lambda spec, n, inbox: "no json here"
        h, _ = self.host(attempts=2)
        with self.assertRaises(workflow.AgentRefused) as got:
            h.agent("list", {"schema": self.SCHEMA})
        self.assertIn("2 answers", str(got.exception))
        self.assertTrue(self.a.read_status(self.spec_of().id).get("finish"))

    def test_a_schema_that_is_not_an_object_is_refused_unstarted(self):
        from yvsai.core import workflow

        h, _ = self.host()
        for bad in (
            {"type": "string"},
            {
                "type": "object",
                "properties": {},
                "required": ["x"],
                "additionalProperties": False,
            },
            "not a schema",
        ):
            with self.subTest(bad=bad):
                with self.assertRaises(workflow.AgentRefused):
                    h.agent("list", {"schema": bad})
        self.assertEqual(self.launched, [])


class TheValidator(unittest.TestCase):
    def check(self, value, schema):
        from yvsai.core import workflow_agents

        return workflow_agents.mismatch(value, schema)

    def test_the_common_keywords(self):
        s = {
            "type": "object",
            "required": ["a"],
            "additionalProperties": False,
            "properties": {
                "a": {"type": "integer", "minimum": 0},
                "b": {"enum": ["x", "y"]},
                "c": {"type": ["string", "null"], "maxLength": 3},
            },
        }
        self.assertEqual(self.check({"a": 1, "b": "x", "c": None}, s), "")
        self.assertIn("a", self.check({}, s))
        self.assertIn("integer", self.check({"a": 1.5}, s))
        self.assertIn("minimum", self.check({"a": -1}, s))
        self.assertIn("one of", self.check({"a": 1, "b": "z"}, s))
        self.assertIn("d", self.check({"a": 1, "d": 2}, s))
        self.assertIn("long", self.check({"a": 1, "c": "abcd"}, s))
        # A boolean is not a number, as JSON Schema says.
        self.assertIn("integer", self.check({"a": True}, s))


class Cancel(_Home):
    def test_cancel_ends_every_child_and_the_wait(self):
        hold = threading.Event()
        self.addCleanup(hold.set)

        def replies(spec, n, inbox):
            hold.wait(10)
            return "late"

        self.replies = replies
        h, _ = self.host()
        got = {}
        th = threading.Thread(target=lambda: got.update(v=h.agent("x", {})))
        th.start()
        for _ in range(200):
            if self.launched:
                break
            time.sleep(0.01)
        time.sleep(0.1)
        h.cancel()
        th.join(5)
        self.assertFalse(th.is_alive())
        self.assertIsNone(got["v"])
        self.assertEqual(
            self.a.read_status(self.spec_of().id).get("state"), "killed"
        )


@unittest.skipUnless(shutil.which("node"), "node is not on PATH here")
class ThroughNode(_Home):
    """The two halves together: a script under the real harness, each of its
    agents a stand-in child of this tree."""

    def test_a_pipeline_of_subagents(self):
        from yvsai.core import workflow

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        script = os.path.join(tmp.name, "w.js")
        with open(script, "w") as f:
            f.write(
                "export const meta = {name: 'audit', description: 'd'}\n"
                "phase('Read')\n"
                "const r = await pipeline(args, f => agent('read ' + f,"
                " {label: f}))\n"
                "return r\n"
            )
        h, events = self.host()
        out = workflow.run_script(script, ["a.py", "b.py"], h)
        self.assertIsNone(out.error, out.error)
        self.assertEqual(out.value, ["done: read a.py", "done: read b.py"])
        self.assertEqual(len(self.launched), 2)
        self.assertIn(("phase", "Read", ""), events)


if __name__ == "__main__":
    unittest.main()
