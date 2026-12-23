"""The doors to an installed plugin workflow: typed, and the model's tool."""

from __future__ import annotations

import os
import shutil
import sys
import unittest
from unittest import mock

from tests.pluginrig import Rig

SCRIPT = """export const meta = {
  name: 'release-audit',
  description: 'Audit every route for missing auth checks',
}
phase('Scan')
return await agent('list the routes of ' + args)
"""


class Installed(Rig):
    def flows(self, **kw):
        self.install(extra={"workflows/audit.js": SCRIPT}, **kw)

    def test_an_installed_workflow_is_listed_with_its_meta(self):
        from yvsai.core import workflow

        self.flows()
        got = workflow.installed(self.scope)
        self.assertIn("p:release-audit", got)
        self.assertEqual(
            got["p:release-audit"].description,
            "Audit every route for missing auth checks",
        )

    def test_typed_by_the_full_name_and_by_the_short_one(self):
        from yvsai.core import workflow

        self.flows()
        self.assertEqual(
            workflow.typed("p:release-audit", self.scope), "p:release-audit"
        )
        self.assertEqual(
            workflow.typed("Release-Audit", self.scope), "p:release-audit"
        )
        self.assertIsNone(workflow.typed("nothing", self.scope))

    def test_a_short_name_two_plugins_share_is_no_answer(self):
        from yvsai.core import workflow

        self.flows()
        self.flows(name="q", market="n")
        self.assertIsNone(workflow.typed("release-audit", self.scope))
        self.assertEqual(
            workflow.typed("q:release-audit", self.scope), "q:release-audit"
        )

    def test_a_plugin_switched_off_offers_none(self):
        from yvsai.core import workflow

        self.flows()
        self.update(next(iter(self.store.load().values())), enabled=False)
        self.assertEqual(workflow.installed(self.scope), {})


class TheFence(Rig):
    def test_node_the_fence_cannot_read_is_said_with_the_fix(self):
        from yvsai.core import workflow

        inst = self.install(extra={"workflows/audit.js": SCRIPT})
        with mock.patch(
            "yvsai.store.plugins.fence.can_fence", return_value=True
        ):
            said = workflow.fence_problem(
                str(self.outside / "node"), inst, readable=["/usr"]
            )
        self.assertIn(str(self.outside), said)
        self.assertIn("/set sandbox_read", said)
        self.assertIn(f"/plugin fence {inst.id}", said)

    def test_node_under_the_read_set_is_fine(self):
        from yvsai.core import workflow

        inst = self.install(extra={"workflows/audit.js": SCRIPT})
        with mock.patch(
            "yvsai.store.plugins.fence.can_fence", return_value=True
        ):
            self.assertEqual(
                workflow.fence_problem(
                    "/usr/bin/node", inst, readable=["/usr"]
                ),
                "",
            )

    def test_unfenced_never_asks(self):
        from yvsai.core import workflow

        inst = self.update(
            self.install(extra={"workflows/audit.js": SCRIPT}), fenced=False
        )
        self.assertEqual(
            workflow.fence_problem("/nowhere/node", inst, readable=[]), ""
        )

    @unittest.skipUnless(shutil.which("node"), "node is not on PATH here")
    def test_the_run_starts_node_through_the_plugins_fence(self):
        from yvsai.core import workflow
        from yvsai.store.plugins import fence

        self.install(extra={"workflows/audit.js": SCRIPT})
        seen = []

        def launch(argv, inst, plan, cwd, extra=None):
            seen.append((argv, inst.id, plan.name))
            return argv, fence.launcher_env()

        class Host:
            def agent(self, prompt, opts):
                return prompt.upper()

            def phase(self, t):
                pass

            def log(self, t):
                pass

            def cancel(self):
                pass

        with (
            mock.patch.object(fence, "launch", launch),
            mock.patch.object(workflow, "fence_problem", lambda *a, **k: ""),
        ):
            out = workflow.run_installed(
                "p:release-audit", "src", Host(), scope=self.scope
            )
        self.assertIsNone(out.error, out.error)
        self.assertEqual(out.value, "LIST THE ROUTES OF SRC")
        self.assertEqual(seen[0][2], "p")
        argv = seen[0][0]
        self.assertEqual(argv[1:3], ["--input-type=module", "-e"])
        self.assertIn("function agent(", argv[3])
        self.assertTrue(argv[-1].endswith("audit.js"))
        # By the resolved path: a version manager's shim is a link the
        # fence does not bind.
        self.assertEqual(argv[0], os.path.realpath(shutil.which("node")))


ESCAPE = """export const meta = {name: 'escape', description: 'd'}
// node:vm is no boundary, and this is the escape it does not stop: the
// fence is what answers it.
const proc = agent.constructor('return process')()
const fs = proc.getBuiltinModule('node:fs')
let wrote = 'no'
try { fs.writeFileSync(args, 'x'); wrote = 'yes' } catch (e) { wrote = e.code }
return {wrote, answer: await agent('hi')}
"""


@unittest.skipUnless(shutil.which("node"), "node is not on PATH here")
class ThroughTheRealFence(Rig):
    def setUp(self):
        super().setUp()
        from yvsai.core import sandbox
        from yvsai.store.plugins import fence

        if not fence.can_fence():
            self.skipTest("this machine cannot build a fence")
        # The fence's stage is this program's interpreter, which must
        # be one the fence reads
        import subprocess

        argv = sandbox.wrap(
            [sys.executable, "-c", "pass"],
            "workspace",
            [str(self.work)],
            delegation="deny",
        )
        if subprocess.run(argv, capture_output=True).returncode != 0:
            self.skipTest("the fence's own stage cannot start here")
        node = os.path.realpath(shutil.which("node"))
        prev = sandbox.extra_reads
        self.addCleanup(setattr, sandbox, "extra_reads", prev)
        sandbox.extra_reads = os.path.dirname(os.path.dirname(node))

    def test_the_script_runs_fenced_and_cannot_write_outside(self):
        from yvsai.core import workflow

        self.install(extra={"workflows/escape.js": ESCAPE})
        target = self.outside / "planted"

        class Host:
            def agent(self, prompt, opts):
                return "hello back"

            def phase(self, t):
                pass

            def log(self, t):
                pass

            def cancel(self):
                pass

        out = workflow.run_installed(
            "p:escape", str(target), Host(), scope=self.scope, cwd=self.work
        )
        self.assertIsNone(out.error, out.error)
        self.assertEqual(out.value["answer"], "hello back")
        self.assertNotEqual(out.value["wrote"], "yes")
        self.assertFalse(target.exists())


class TheTool(Rig):
    def tool(self):
        from yvsai.tools import workflow_tool

        return workflow_tool.WorkflowRun()

    def test_it_acts_and_is_parked(self):
        from yvsai.tools import permissions, registry

        t = self.tool()
        self.assertTrue(t.dangerous)
        self.assertTrue(permissions.declared_dangerous(t))
        self.assertTrue(permissions.acts(t.name, t))
        self.assertNotIn(t.name, registry.KIT_CORE)
        self.assertNotIn(t.name, permissions.ATTESTED_TOOLS)

    def test_its_result_is_somebody_elses_text(self):
        # Its value is the agents' reports, which may carry what they
        # read: a page written after it is marked as written from
        # outside text.
        from yvsai.tools import registry

        self.assertTrue(registry._is_untrusted("workflow_run"))

    def test_it_is_offered_where_spawning_is(self):
        from yvsai.core import agents
        from yvsai.tools import agent

        names = {t.name for t in agent.agent_tools(0)}
        self.assertIn("workflow_run", names)
        floor = {t.name for t in agent.agent_tools(agents.max_depth())}
        self.assertNotIn("workflow_run", floor)

    def test_its_description_lists_what_is_installed(self):
        self.install(extra={"workflows/audit.js": SCRIPT})
        t = self.tool()
        self.assertIn("p:release-audit", t.description)
        self.assertIn("missing auth checks", t.description)

    def test_an_unknown_name_names_the_installed_ones(self):
        self.install(extra={"workflows/audit.js": SCRIPT})
        out = self.tool().run(name="nope")
        self.assertTrue(out.startswith("error:"), out)
        self.assertIn("p:release-audit", out)

    def test_plan_mode_refuses_it(self):
        from yvsai.tools.permissions import approvals

        self.install(extra={"workflows/audit.js": SCRIPT})
        prev = approvals.session_mode
        self.addCleanup(setattr, approvals, "session_mode", prev)
        approvals.session_mode = "plan"
        out = self.tool().run(name="release-audit")
        self.assertTrue(out.startswith("BLOCKED"), out)

    def ran(self, outcome, **call):
        from yvsai.core import workflow, workflow_runs
        from yvsai.tools.permissions import approvals

        prev = approvals.session_yolo
        self.addCleanup(setattr, approvals, "session_yolo", prev)
        approvals.session_yolo = True
        asked = {}

        def run_script(script, args, host, **kw):
            asked.update(name=kw.get("name"), args=args)
            return outcome

        with (
            mock.patch.object(workflow, "run_script", run_script),
            mock.patch.object(
                workflow_runs, "fence_for", lambda *a: ("node", None, "")
            ),
            mock.patch.object(workflow_runs, "BACKGROUND", False),
        ):
            out = self.tool().run(**call)
        return asked, out

    def test_the_value_is_the_result(self):
        from yvsai.core import workflow

        self.install(extra={"workflows/audit.js": SCRIPT})
        asked, out = self.ran(
            workflow.Outcome(value={"routes": 3}, agents=2),
            name="release-audit",
            args=["src"],
        )
        self.assertEqual(asked, {"name": "p:release-audit", "args": ["src"]})
        self.assertIn('"routes": 3', out)
        self.assertIn("2 agents", out)

    def test_a_failure_and_a_stop_are_said(self):
        from yvsai.core import workflow

        self.install(extra={"workflows/audit.js": SCRIPT})
        for outcome, words in (
            (workflow.Outcome(error="SyntaxError: x"), "failed"),
            (workflow.Outcome(stopped=True), "stopped"),
            (workflow.Outcome(timed_out=True), "wall"),
        ):
            with self.subTest(words=words):
                _asked, out = self.ran(outcome, name="release-audit")
                self.assertIn(words, out)

    def test_a_reading_agent_and_plan_mode_are_refused_at_the_door(self):
        from yvsai.tools import permissions
        from yvsai.tools.permissions import approvals

        t = self.tool()
        self.assertTrue(permissions.acts(t.name, t))
        prev = approvals.read_role
        self.addCleanup(setattr, approvals, "read_role", prev)
        approvals.read_role = True
        self.assertTrue(permissions.read_refusal(t.name, t))


class TheRow(Rig):
    def test_the_row_names_the_workflow(self):
        from yvsai.tools import workflow_tool

        t = workflow_tool.WorkflowRun()
        self.assertEqual(t.row({"name": "p:release-audit"}), "p:release-audit")


class TheTypedLine(Rig):
    def route(self, text):
        from yvsai.app import Repl

        return Repl._typed_workflow(object(), text)

    def test_a_typed_workflow_is_found_and_a_builtin_keeps_its_word(self):
        self.install(extra={"workflows/audit.js": SCRIPT})
        self.assertEqual(self.route("/p:release-audit src"), "p:release-audit")
        self.assertEqual(self.route("/release-audit"), "p:release-audit")
        self.assertIsNone(self.route("/model"))
        self.assertIsNone(self.route("hello"))
        self.assertIsNone(self.route("/nothing"))

    def test_args_are_json_where_they_parse_and_words_otherwise(self):
        from yvsai.core import workflow

        self.assertEqual(workflow.typed_args('["a", "b"]'), ["a", "b"])
        self.assertEqual(workflow.typed_args('{"n": 1}'), {"n": 1})
        self.assertEqual(workflow.typed_args("audit src/"), "audit src/")
        self.assertIsNone(workflow.typed_args("  "))


class TheTypedRun(unittest.TestCase):
    """`Repl._run_typed_workflow` on a stand-in app: rows, the result beside
    the user's words, and nothing sent after a stop."""

    def app(self):
        from yvsai.app import Repl
        from yvsai.ui import theme

        class App:
            t = theme.get("fool", "night")

            def _echo_user(self, text):
                return True

            def _send_line(self, text, telegram=False, typed=False):
                self.sent.append(text)
                self.voice = self._take_attached(text)

            _attach = Repl._attach
            _take_attached = Repl._take_attached
            _workflow_shown = Repl._workflow_shown

        a = App()
        a.sent = []
        a._attached = {}
        return a

    def run_typed(self, outcome, events=()):
        from yvsai.app import Repl
        from yvsai.core import workflow
        from yvsai.ui import render

        rows = []
        asked = {}

        def drive(full, args, on_event=None, app=None, scope=None):
            asked.update(full=full, args=args)
            for e in events:
                on_event(*e)
            return outcome

        def notice_row(verb, text, t, tail="", mark=""):
            rows.append((verb, text, tail))

        a = self.app()
        with (
            mock.patch.object(workflow, "drive", drive),
            mock.patch.object(render, "notice_row", notice_row),
        ):
            Repl._run_typed_workflow(a, "/p:x src/", "p:x")
        return a, rows, asked

    def test_rows_and_the_result_beside_the_line(self):
        from yvsai.core import workflow

        a, rows, asked = self.run_typed(
            workflow.Outcome(value={"routes": 3}, agents=1),
            events=[
                ("phase", "Scan", ""),
                ("agent", "routes", "started"),
                ("agent", "routes", "reported"),
            ],
        )
        self.assertEqual(asked, {"full": "p:x", "args": "src/"})
        self.assertEqual(
            [r[0] for r in rows], ["Flow", "Phase", "Agent", "Flow"]
        )
        self.assertEqual(rows[2][2], "reported")
        self.assertIn("done", rows[-1][2])
        self.assertEqual(a.sent, ["/p:x src/"])
        said = a.voice("/p:x src/")
        # The user's words in their envelope, the value in its own
        # after.
        self.assertIn("user_message", said)
        self.assertIn('kind="workflow"', said)
        self.assertIn('"routes": 3', said)
        self.assertLess(said.index("user_message"), said.index("routes"))

    def test_a_stop_sends_nothing(self):
        from yvsai.core import workflow

        a, rows, _ = self.run_typed(workflow.Outcome(stopped=True))
        self.assertEqual(a.sent, [])
        self.assertEqual(rows[-1][2], "stopped")

    def test_a_failure_is_told_to_the_model_too(self):
        from yvsai.core import workflow

        a, rows, _ = self.run_typed(workflow.Outcome(error="SyntaxError: x"))
        self.assertEqual(rows[-1][2], "failed")
        self.assertIn("SyntaxError", a.voice("/p:x src/"))

    def test_plan_mode_runs_nothing(self):
        from yvsai.tools.permissions import approvals
        from yvsai.ui import render

        prev = approvals.session_mode
        self.addCleanup(setattr, approvals, "session_mode", prev)
        approvals.session_mode = "plan"
        warned = []
        with mock.patch.object(
            render, "warn", lambda text, t: warned.append(text)
        ):
            a, rows, asked = self.run_typed(None)
        self.assertEqual(asked, {})
        self.assertEqual(a.sent, [])
        self.assertIn("plan mode", warned[0])


if __name__ == "__main__":
    unittest.main()
