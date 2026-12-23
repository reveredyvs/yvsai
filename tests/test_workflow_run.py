"""A workflow script runs under Node, and every agent it asks for is asked of
yvsai over the pipe.
"""

from __future__ import annotations

import os
import shutil
import tempfile
import threading
import time
import unittest
import unittest.mock
from pathlib import Path

NODE = shutil.which("node")
NEEDS_NODE = unittest.skipUnless(NODE, "node is not on PATH here")


class Host:
    """Answers `agent()` itself: by `answer(prompt, opts)` where given, else
    with the prompt upper-cased."""

    def __init__(self, answer=None, hold=None):
        self.answer = answer
        self.hold = hold  # an Event an agent waits on before answering
        self.asked: list[tuple[str, dict]] = []
        self.events: list[tuple[str, str]] = []
        self.live = 0
        self.most = 0
        self.cancelled = 0
        self.lock = threading.Lock()

    def agent(self, prompt, opts):
        with self.lock:
            self.asked.append((prompt, opts))
            self.live += 1
            self.most = max(self.most, self.live)
        try:
            if self.hold is not None:
                self.hold.wait(30)
            else:
                time.sleep(0.05)
            if self.answer is not None:
                return self.answer(prompt, opts)
            return prompt.upper()
        finally:
            with self.lock:
                self.live -= 1

    def phase(self, title):
        self.events.append(("phase", title))

    def log(self, text):
        self.events.append(("log", text))

    def cancel(self):
        self.cancelled += 1


class Case(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)

    def script(self, body: str, meta: str = "{name: 't', description: 'd'}"):
        p = self.tmp / "w.js"
        p.write_text(f"export const meta = {meta}\n{body}\n")
        return p

    def run_it(self, body, host=None, args=None, **kw):
        from yvsai.core import workflow

        host = host or Host()
        out = workflow.run_script(self.script(body), args, host, **kw)
        return out, host


@NEEDS_NODE
class TheScriptAPI(Case):
    def test_an_agent_answer_is_the_value_and_the_return_is_the_result(self):
        out, host = self.run_it(
            "const a = await agent('hello', {label: 'greet'})\nreturn {a}"
        )
        self.assertIsNone(out.error, out.error)
        self.assertEqual(out.value, {"a": "HELLO"})
        self.assertEqual(host.asked[0][0], "hello")
        self.assertEqual(host.asked[0][1]["label"], "greet")

    def test_args_reach_the_script_verbatim(self):
        out, _ = self.run_it("return args.map(x => x * 2)", args=[1, 2, 3])
        self.assertEqual(out.value, [2, 4, 6])
        out, _ = self.run_it("return typeof args")
        self.assertEqual(out.value, "undefined")

    def test_parallel_is_a_barrier_and_a_throw_is_null(self):
        out, _ = self.run_it(
            "return await parallel([\n"
            "  () => agent('a'),\n"
            "  () => { throw new Error('no') },\n"
            "  () => agent('c'),\n"
            "])"
        )
        self.assertEqual(out.value, ["A", None, "C"])

    def test_pipeline_runs_each_item_through_every_stage(self):
        out, _ = self.run_it(
            "return await pipeline(['x', 'y'],\n"
            "  item => agent(item),\n"
            "  (prev, item, i) => prev + ':' + item + ':' + i,\n"
            ")"
        )
        self.assertEqual(out.value, ["X:x:0", "Y:y:1"])

    def test_a_stage_that_throws_drops_its_item_to_null(self):
        out, _ = self.run_it(
            "return await pipeline([1, 2],\n"
            "  n => { if (n === 1) throw new Error('x'); return n },\n"
            "  n => n * 10)"
        )
        self.assertEqual(out.value, [None, 20])

    def test_phase_and_log_reach_the_host_in_order(self):
        out, host = self.run_it(
            "phase('Scan')\nlog('found 2')\nawait agent('a')\nphase('Fix')"
        )
        self.assertIsNone(out.error)
        self.assertEqual(
            host.events,
            [("phase", "Scan"), ("log", "found 2"), ("phase", "Fix")],
        )
        # And an agent with no phase of its own is in the current one.
        self.assertEqual(host.asked[0][1]["phase"], "Scan")

    def test_a_schema_rides_to_the_host_and_an_object_comes_back(self):
        schema = {"type": "object", "properties": {"n": {"type": "number"}}}

        def answer(prompt, opts):
            self.assertEqual(opts["schema"], schema)
            return {"n": 4}

        out, _ = self.run_it(
            "const r = await agent('count', {schema: "
            '{type: "object", properties: {n: {type: "number"}}}})\n'
            "return r.n + 1",
            host=Host(answer),
        )
        self.assertEqual(out.value, 5)

    def test_undefined_returns_null(self):
        out, _ = self.run_it("await agent('a')")
        self.assertIsNone(out.error)
        self.assertIsNone(out.value)


@NEEDS_NODE
class WhatTheScriptCannotReach(Case):
    def test_no_require_no_process_no_import(self):
        out, _ = self.run_it(
            "return [typeof require, typeof process, typeof module,"
            " typeof globalThis.fetch]"
        )
        self.assertEqual(out.value, ["undefined"] * 4)

    def test_dynamic_import_fails_the_run(self):
        out, _ = self.run_it("const fs = await import('node:fs')\nreturn 1")
        self.assertIsNotNone(out.error)
        self.assertIsNone(out.value)

    def test_a_throw_is_the_runs_error_with_its_line(self):
        out, _ = self.run_it("await agent('a')\nthrow new Error('boom')")
        self.assertIn("boom", out.error)

    def test_a_syntax_error_is_said(self):
        out, host = self.run_it("return (")
        self.assertIn("SyntaxError", out.error)
        self.assertEqual(host.asked, [])

    def test_a_refusal_rejects_the_agent_call(self):
        from yvsai.core import workflow

        def answer(prompt, opts):
            raise workflow.AgentRefused("BLOCKED: plan mode writes nothing")

        out, _ = self.run_it(
            "try { await agent('a') } catch (e) { return 'caught: ' +"
            " e.message }",
            host=Host(answer),
        )
        self.assertEqual(
            out.value, "caught: BLOCKED: plan mode writes nothing"
        )

    def test_an_agent_that_failed_is_null(self):
        def answer(prompt, opts):
            raise RuntimeError("the provider fell over")

        out, _ = self.run_it("return await agent('a')", host=Host(answer))
        self.assertIsNone(out.error)
        self.assertIsNone(out.value)


@NEEDS_NODE
class TheLimits(Case):
    def test_agents_at_once_are_capped(self):
        out, host = self.run_it(
            "return await parallel([1,2,3,4,5,6].map(n => () =>"
            " agent('a' + n)))",
            cap=2,
        )
        self.assertEqual(len(out.value), 6)
        self.assertLessEqual(host.most, 2)
        self.assertEqual(host.most, 2)

    def test_agents_in_all_are_capped(self):
        out, host = self.run_it(
            "const r = []\nfor (let i = 0; i < 5; i++) {\n"
            "  try { r.push(await agent('a' + i)) }"
            " catch (e) { r.push(e.message) }\n}\nreturn r",
            total=3,
        )
        self.assertEqual(out.value[:3], ["A0", "A1", "A2"])
        self.assertIn("3 agents", out.value[3])
        self.assertEqual(len(host.asked), 3)

    def test_the_wall_ends_a_run_and_cancels_its_agents(self):
        hold = threading.Event()
        self.addCleanup(hold.set)
        host = Host(hold=hold)
        t0 = time.monotonic()
        out, _ = self.run_it("return await agent('a')", host=host, wall=1.0)
        self.assertLess(time.monotonic() - t0, 10)
        self.assertTrue(out.timed_out)
        self.assertIsNone(out.value)
        self.assertGreaterEqual(host.cancelled, 1)

    def test_abort_ends_every_live_run(self):
        from yvsai.core import workflow

        hold = threading.Event()
        self.addCleanup(hold.set)
        host = Host(hold=hold)
        result = {}

        def go():
            result["out"] = workflow.run_script(
                self.script("return await agent('a')"), None, host
            )

        th = threading.Thread(target=go)
        th.start()
        for _ in range(200):
            if host.asked:
                break
            time.sleep(0.02)
        workflow.abort()
        th.join(10)
        self.assertFalse(th.is_alive())
        self.assertTrue(result["out"].stopped)
        self.assertGreaterEqual(host.cancelled, 1)
        self.assertEqual(workflow.live_runs(), 0)

    def test_the_node_process_is_gone_after_a_stop(self):
        from yvsai.core import workflow

        hold = threading.Event()
        self.addCleanup(hold.set)
        host = Host(hold=hold)
        seen = {}

        def launch(argv):
            seen["argv"] = argv
            return argv, dict(os.environ)

        def stop_soon():
            for _ in range(200):
                if host.asked:
                    break
                time.sleep(0.02)
            workflow.abort()

        threading.Thread(target=stop_soon).start()
        out = workflow.run_script(
            self.script("return await agent('a')"),
            None,
            host,
            launch=launch,
        )
        self.assertTrue(out.stopped)
        self.assertIsNotNone(out.pid)
        with self.assertRaises(ProcessLookupError):
            os.kill(out.pid, 0)


class TheSettings(unittest.TestCase):
    def test_both_limits_are_declared_settings(self):
        from yvsai.core import params

        names = params.ALL
        self.assertEqual(names["workflow_agents"].default, 4)
        self.assertEqual(names["workflow_minutes"].default, 60)

    def test_the_saved_values_are_read(self):
        from yvsai.core import workflow
        from yvsai.store import settings

        with unittest.mock.patch.object(
            settings,
            "load_settings",
            lambda: {"workflow_agents": 1, "workflow_minutes": 2},
        ):
            self.assertEqual(workflow.setting("workflow_agents", 4), 1)
            self.assertEqual(workflow.setting("workflow_minutes", 60), 2)


class NoNode(unittest.TestCase):
    def test_a_missing_node_says_where_it_comes_from(self):
        from yvsai.core import workflow

        said = workflow.node_problem(which=lambda name: None)
        self.assertIn("node is not on PATH", said)
        self.assertIn("nodejs.org", said)

    def test_with_node_there_is_no_problem(self):
        from yvsai.core import workflow

        self.assertEqual(
            workflow.node_problem(which=lambda name: "/usr/bin/node"), ""
        )

    def test_a_run_without_node_is_an_error_and_starts_nothing(self):
        from yvsai.core import workflow

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        p = Path(tmp.name) / "w.js"
        p.write_text("return 1\n")
        host = Host()
        out = workflow.run_script(p, None, host, node="")
        self.assertIn("node is not on PATH", out.error)
        self.assertEqual(host.asked, [])


if __name__ == "__main__":
    unittest.main()
