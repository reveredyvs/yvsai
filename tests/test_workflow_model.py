"""Workflows the model runs with no plugin."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest import mock

from tests.test_workflow_run import NEEDS_NODE, Host

SCRIPT = (
    "export const meta = {name: 'tidy', description: 'Tidy the docs', "
    "phases: ['Find', 'Fix']}\n"
    "phase('Find')\nreturn await agent('find ' + args)\n"
)


class Home(unittest.TestCase):
    """A throwaway home, a working folder and an empty registry of runs."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()
        self.home = self.tmp / "home"
        self.home.mkdir()
        self.work = self.tmp / "work"
        self.work.mkdir()
        p = mock.patch.dict(os.environ, {"YVSAI_HOME": str(self.home)})
        p.start()
        self.addCleanup(p.stop)
        cwd = os.getcwd()
        os.chdir(self.work)
        self.addCleanup(os.chdir, cwd)
        from yvsai.core import workflow_runs

        workflow_runs.forget_all()
        self.addCleanup(workflow_runs.forget_all)
        self.runs = workflow_runs

    def person(self, name: str, text: str) -> Path:
        from yvsai import paths

        d = paths.user_workflows_dir()
        d.mkdir(parents=True, exist_ok=True)
        p = d / f"{name}.js"
        p.write_text(text)
        return p

    def repo(self, name: str, text: str) -> Path:
        d = self.work / ".yvsai" / "workflows"
        d.mkdir(parents=True, exist_ok=True)
        p = d / f"{name}.js"
        p.write_text(text)
        return p


class TheSources(Home):
    def test_a_name_is_looked_for_in_precedence(self):
        from yvsai.core import workflow_sources as ws

        self.repo("tidy", SCRIPT.replace("Tidy the docs", "repo's"))
        self.assertEqual(ws.find("tidy").kind, "repo")
        self.person("tidy", SCRIPT.replace("Tidy the docs", "mine"))
        got = ws.find("tidy")
        self.assertEqual(got.kind, "person")
        self.assertEqual(got.description, "mine")

    def test_named_by_the_meta_and_the_file_where_none(self):
        from yvsai.core import workflow_sources as ws

        self.person("file-name", SCRIPT)
        self.person("bare", "return 1\n")
        every = ws.available()
        self.assertIn("tidy", every)
        self.assertIn("bare", every)
        self.assertNotIn("file-name", every)

    def test_phases_from_the_meta_or_the_body(self):
        from yvsai.core import workflow_sources as ws

        self.assertEqual(ws.inline(SCRIPT).phases, ["Find", "Fix"])
        body = "phase('One')\nphase(\"Two\")\nphase(`x${y}`)\nphase('One')"
        self.assertEqual(ws.inline(body).phases, ["One", "Two"])

    def test_a_character_a_card_would_not_show_is_refused(self):
        from yvsai.core import workflow_sources as ws

        for ch in ("\u202e", "\u2066", "\u200b", "\x1b", "\x07", "\u061c"):
            with self.subTest(ch=repr(ch)):
                said = ws.hidden(f"return 1\n// a{ch}b\n")
                self.assertIn(f"U+{ord(ch):04X}", said)
                self.assertIn("line 2", said)
        self.assertEqual(ws.hidden("a\tb\r\nc\n"), "")
        self.assertEqual(ws.hidden("\ufeffreturn 1"), "")

    def test_a_path_the_read_fence_withholds_is_not_opened(self):
        from yvsai.core import workflow_sources as ws

        with mock.patch(
            "yvsai.core.sandbox.withheld", lambda p, cwd=None: "a secret"
        ):
            got = ws.from_path(str(self.work / "x.js"))
        self.assertIsInstance(got, str)
        self.assertIn("a secret", got)

    def test_a_script_on_disk_by_its_path(self):
        from yvsai.core import workflow_sources as ws

        p = self.work / "flows" / "mine.js"
        p.parent.mkdir()
        p.write_text(SCRIPT)
        got = ws.from_path("flows/mine.js")
        self.assertEqual((got.kind, got.name), ("path", "tidy"))
        self.assertIn("no script", ws.from_path("nope.js"))


class TheRepositorysYes(Home):
    def test_kept_by_path_and_hash_and_asked_again_on_a_change(self):
        from yvsai import paths
        from yvsai.core import workflow_sources as ws

        p = self.repo("tidy", SCRIPT)
        src = ws.find("tidy")
        self.assertFalse(ws.trusted(src))
        ws.trust(src)
        self.assertTrue(ws.trusted(ws.find("tidy")))
        self.assertTrue(
            str(paths.workflow_trust_file()).startswith(
                str(paths.user_workflows_dir())
            )
        )
        p.write_text(SCRIPT + "\n// changed\n")
        self.assertFalse(ws.trusted(ws.find("tidy")))
        # Nothing is written into the repository.
        self.assertEqual(
            sorted(x.name for x in (self.work / ".yvsai").rglob("*")),
            ["tidy.js", "workflows"],
        )


class TheFoldersAreProtected(Home):
    def test_the_persons_and_the_sessions_runs(self):
        from yvsai import paths
        from yvsai.tools import permissions

        dirs = permissions.protected_dirs()
        self.assertIn(str(paths.user_workflows_dir()), dirs)
        self.assertIn(str(paths.session_workflows_dir()), dirs)
        for target in (
            paths.user_workflows_dir() / "x.js",
            paths.workflow_trust_file(),
        ):
            with self.subTest(target=target):
                self.assertTrue(
                    permissions.writing_here_is_hardline(str(target)),
                    target,
                )

    def test_every_sessions_runs_by_a_command(self):
        from yvsai import paths
        from yvsai.tools import permissions

        root = paths.projects_root()
        other = root / "elsewhere" / "sessions" / "abc" / "workflows" / "w1"
        hit = permissions.touches_protected_dir(f"cp x {other}/journal.jsonl")
        self.assertTrue(hit.rstrip("/").endswith("/workflows"), hit)


class TheBudget(unittest.TestCase):
    def test_read_off_the_persons_words(self):
        from yvsai.core.workflow_runs import budget_in

        self.assertEqual(budget_in("audit it +500k"), 500_000)
        self.assertEqual(budget_in("+1.5m please"), 1_500_000)
        self.assertEqual(budget_in("+2M"), 2_000_000)
        self.assertEqual(budget_in("+200k then +300k"), 300_000)
        for none in ("500k", "x+500k", "+500kb", "1+5k", "no budget"):
            with self.subTest(text=none):
                self.assertIsNone(budget_in(none))

    def test_only_the_person_sets_it(self):
        from yvsai.core import provenance, workflow_runs
        from yvsai.core.client import Message

        typed = Message("user", provenance.user_message("map it all +300k"))
        model = Message("assistant", "I will spend +900k")
        app = NS(history=[typed, model])
        self.assertEqual(workflow_runs.person_budget(app), 300_000)
        note = Message(
            "user", provenance.system_note("+999k", kind="x") + "\n"
        )
        app = NS(history=[typed, note])
        self.assertEqual(workflow_runs.person_budget(app), 300_000)
        later = Message("user", provenance.user_message("now without one"))
        app = NS(history=[typed, later])
        self.assertIsNone(workflow_runs.person_budget(app))


class Stand(Home):
    def stand(self, outcome=None, hold=None):
        from yvsai.core import workflow

        self.handed: list[dict] = []
        out = outcome or workflow.Outcome(value="done", agents=1)

        def run_script(script, args, host, **kw):
            self.handed.append({"args": args, **kw})
            live = NS(stop=lambda why: hold.set() if hold else None)
            live.spent = lambda: 0
            if kw.get("on_run"):
                kw["on_run"](live)
            if hold is not None:
                hold.wait(10)
                return workflow.Outcome(stopped=True)
            return out

        p = mock.patch.object(workflow, "run_script", run_script)
        p.start()
        self.addCleanup(p.stop)
        p = mock.patch.object(
            self.runs, "fence_for", lambda *a: ("node", None, "")
        )
        p.start()
        self.addCleanup(p.stop)
        p = mock.patch.object(
            self.runs, "strict_problem", lambda node=None: ""
        )
        p.start()
        self.addCleanup(p.stop)


class ARun(Stand):
    def test_its_folder_holds_the_script_the_args_and_the_meta(self):
        from yvsai import paths
        from yvsai.core import workflow_sources as ws

        self.stand()
        run = self.runs.start(ws.inline(SCRIPT), ["docs"], background=False)
        d = paths.workflow_run_dir(run.id)
        self.assertEqual((d / "script.js").read_text(), SCRIPT)
        self.assertEqual(json.loads((d / "args.json").read_text()), ["docs"])
        meta = json.loads((d / "meta.json").read_text())
        self.assertEqual((meta["name"], meta["kind"]), ("tidy", "inline"))
        self.assertTrue(str(d).startswith(str(paths.session_workflows_dir())))
        self.assertFalse(any(self.work.iterdir()))
        # The text rides the pipe; the journal is the run's own.
        handed = self.handed[0]
        self.assertEqual(handed["source"], SCRIPT)
        self.assertEqual(handed["journal"].path, d / "journal.jsonl")

    def test_the_registry_says_what_stage_two_reads(self):
        from yvsai.core import workflow_sources as ws

        self.stand()
        run = self.runs.start(ws.inline(SCRIPT), None, background=False)
        rows = self.runs.runs()
        self.assertEqual(rows[0]["id"], run.id)
        for key in (
            "id",
            "name",
            "state",
            "phase",
            "agents_done",
            "agents_running",
            "tokens",
            "started",
            "ended",
        ):
            self.assertIn(key, rows[0])
        self.assertEqual(rows[0]["state"], "done")
        self.assertIsNotNone(rows[0]["ended"])

    def test_the_registry_counts_what_the_host_says(self):
        from yvsai.core import workflow
        from yvsai.core import workflow_sources as ws

        self.stand()
        seen_mid = {}
        rows_said = []

        def run_script(script, args, host, **kw):
            host.on_event("phase", "Scan", "")
            host.on_event("agent", "a", "started")
            host.on_event("agent", "b", "started")
            host.on_event("agent", "a", "reported")
            seen_mid.update(self.runs.runs()[0])
            host.on_event("agent", "b", "failed")
            return workflow.Outcome(value=1, agents=2)

        host = NS(on_event=lambda *e: rows_said.append(e))
        with mock.patch.object(workflow, "run_script", run_script):
            self.runs.start(
                ws.inline(SCRIPT), None, background=False, host=host
            )
        self.assertEqual(seen_mid["phase"], "Scan")
        self.assertEqual(
            (seen_mid["agents_done"], seen_mid["agents_running"]), (1, 1)
        )
        row = self.runs.runs()[0]
        self.assertEqual((row["agents_done"], row["agents_running"]), (2, 0))
        self.assertEqual(len(rows_said), 5)

    def test_a_background_run_returns_at_once_and_is_told_once(self):
        from yvsai.core import workflow_sources as ws

        hold = threading.Event()
        self.addCleanup(hold.set)
        self.stand(hold=hold)
        ended = []
        prev = self.runs.on_finished
        self.addCleanup(setattr, self.runs, "on_finished", prev)
        self.runs.on_finished = ended.append
        run = self.runs.start(ws.inline(SCRIPT), None, background=True)
        self.assertEqual(run.state, "running")
        self.assertEqual(self.runs.running(), 1)
        self.assertEqual(self.runs.take_finished(), [])
        self.assertTrue(self.runs.stop(run.id))
        for _ in range(200):
            if ended:
                break
            time.sleep(0.02)
        self.assertEqual([r.id for r in ended], [run.id])
        self.assertEqual(run.state, "stopped")
        self.assertEqual([r.id for r in self.runs.take_finished()], [run.id])
        self.assertEqual(self.runs.take_finished(), [])
        self.assertFalse(self.runs.stop(run.id))

    def test_stage_two_reads_and_stops_through_workflow(self):
        from yvsai.core import workflow
        from yvsai.core import workflow_sources as ws

        hold = threading.Event()
        self.addCleanup(hold.set)
        self.stand(hold=hold)
        run = self.runs.start(ws.inline(SCRIPT), None, background=True)
        self.assertEqual(workflow.runs()[0]["id"], run.id)
        self.assertTrue(workflow.stop(run.id))
        for _ in range(200):
            if run.state != "running":
                break
            time.sleep(0.02)
        self.assertEqual(workflow.runs()[0]["state"], "stopped")
        self.assertFalse(workflow.stop(run.id))

    def test_esc_does_not_reach_a_background_run(self):
        from yvsai.core import workflow

        class Live:
            background = True
            stopped = False

            def stop(self, why):
                self.stopped = True

        bg, fg = Live(), Live()
        fg.background = False
        with workflow._live_lock:
            workflow._live.update({bg, fg})
        try:
            workflow.abort()
        finally:
            with workflow._live_lock:
                workflow._live.difference_update({bg, fg})
        self.assertFalse(bg.stopped)
        self.assertTrue(fg.stopped)

    def test_a_resume_hands_the_old_journal_on(self):
        from yvsai import paths
        from yvsai.core import workflow_sources as ws

        self.stand()
        first = self.runs.start(ws.inline(SCRIPT), None, background=False)
        (paths.workflow_run_dir(first.id) / "journal.jsonl").write_text(
            json.dumps({"i": 1, "key": "k", "value": "kept"}) + "\n"
        )
        old = self.runs.saved(first.id)
        self.assertEqual(old["script"], SCRIPT)
        self.assertEqual(old["journal"][0]["value"], "kept")
        self.runs.start(
            ws.inline(SCRIPT),
            None,
            background=False,
            resume=first.id,
            journal_from=old["journal"],
        )
        journal = self.handed[-1]["journal"]
        self.assertEqual(journal.replay("k"), "kept")
        self.assertIsNone(self.runs.saved("../../etc"))


class TheTool(Stand):
    def tool(self, hook=None):
        from yvsai.tools.workflow_tool import WorkflowRun

        t = WorkflowRun()
        t.approval_hook = hook
        return t

    def mode(self, yolo=False):
        from yvsai.tools.permissions import approvals

        for attr in ("session_yolo", "session_mode"):
            self.addCleanup(setattr, approvals, attr, getattr(approvals, attr))
        approvals.session_yolo = yolo
        approvals.session_mode = "yolo" if yolo else "manual"

    def card_hook(self, answer="once"):
        self.cards: list = []

        def hook(command, what, **kw):
            self.cards.append((command, what, kw))
            return answer

        return hook

    def test_its_parameters(self):
        props = self.tool().parameters["properties"]
        for p in ("script", "name", "script_path", "args", "resume"):
            self.assertIn(p, props)

    def test_the_description_says_the_size_and_the_opt_in_rule(self):
        from yvsai.core import params

        self.assertEqual(params.ALL["workflow_size"].default, "moderate")
        d = self.tool().description
        self.assertIn("ONLY when the person asked", d)
        self.assertIn("fewer than 30 agents", d)
        self.assertIn("advice", d)
        self.assertIn("`workflows` skill", d)
        for word in ("claude", "anthropic", "ultracode"):
            self.assertNotIn(word, d.lower())

    def test_under_yolo_there_is_no_card(self):
        self.stand()
        self.mode(yolo=True)
        hook = self.card_hook()
        out = self.tool(hook).run(script=SCRIPT, args="docs")
        self.assertEqual(self.cards, [])
        self.assertIn("returned", out)
        self.assertIn("resume=", out)

    def test_otherwise_the_card_shows_what_runs_and_nothing_is_kept(self):
        from yvsai.tools.permissions import approvals

        self.stand()
        self.mode()
        hook = self.card_hook("always")
        self.tool(hook).run(script=SCRIPT, args="docs")
        self.assertEqual(len(self.cards), 1)
        command, what, kw = self.cards[0]
        for needed in (
            "tidy",
            "Tidy the docs",
            "Find → Fix",
            "size: moderate",
            'args: "docs"',
            "return await agent('find ' + args)",
        ):
            self.assertIn(needed, command)
        self.assertIn("run it once", kw.get("labels", {}).values())
        # "always" on a script the model wrote keeps nothing: asked
        # again.
        self.tool(hook).run(script=SCRIPT, args="docs")
        self.assertEqual(len(self.cards), 2)
        self.assertFalse(
            approvals.check_tool("workflow_run", "script:" + "0" * 16)
        )

    def test_a_named_ones_always_is_kept_by_its_name(self):
        self.stand()
        self.mode()
        self.person("tidy", SCRIPT)
        hook = self.card_hook("always")
        self.tool(hook).run(name="tidy", args="x")
        self.tool(hook).run(name="tidy", args="x")
        self.assertEqual(len(self.cards), 1)

    def test_a_no_runs_nothing(self):
        self.stand()
        self.mode()
        out = self.tool(self.card_hook("deny")).run(script=SCRIPT)
        self.assertTrue(out.startswith("BLOCKED"), out)
        self.assertEqual(self.handed, [])
        self.assertEqual(self.runs.runs(), [])

    def test_nobody_to_ask_runs_nothing(self):
        self.stand()
        self.mode()
        out = self.tool(None).run(script=SCRIPT)
        self.assertTrue(out.startswith("BLOCKED"), out)
        self.assertEqual(self.handed, [])

    def test_a_repositorys_script_has_its_card_under_yolo_too(self):
        self.stand()
        self.mode(yolo=True)
        self.repo("tidy", SCRIPT)
        hook = self.card_hook("once")
        self.tool(hook).run(name="tidy", args="x")
        self.assertEqual(len(self.cards), 1)
        self.assertIn("repository", self.cards[0][1])
        self.tool(hook).run(name="tidy", args="x")
        self.assertEqual(len(self.cards), 1)
        (self.work / ".yvsai" / "workflows" / "tidy.js").write_text(
            SCRIPT + "// changed\n"
        )
        self.tool(hook).run(name="tidy", args="x")
        self.assertEqual(len(self.cards), 2)

    def test_hidden_characters_are_refused_before_any_card(self):
        self.stand()
        self.mode()
        hook = self.card_hook()
        out = self.tool(hook).run(script=SCRIPT + "// \u202e\n")
        self.assertTrue(out.startswith("error:"), out)
        self.assertIn("U+202E", out)
        self.assertEqual(self.cards, [])

    def test_off_refuses_and_plan_mode_refuses(self):
        from yvsai.tools.permissions import approvals

        self.stand()
        self.mode(yolo=True)
        with mock.patch("yvsai.core.workflow.mode", lambda s=None: "off"):
            out = self.tool().run(script=SCRIPT)
        self.assertIn("workflows off", out)
        approvals.session_mode = "plan"
        self.assertTrue(self.tool().run(script=SCRIPT).startswith("BLOCKED"))
        self.assertEqual(self.handed, [])

    def test_a_machine_that_cannot_fence_refuses_a_strangers_script(self):
        self.stand()
        self.mode(yolo=True)
        with mock.patch.object(
            self.runs, "strict_problem", lambda node=None: "no fence here"
        ):
            out = self.tool().run(script=SCRIPT)
        self.assertIn("no fence here", out)
        self.assertEqual(self.handed, [])

    def test_in_a_terminal_it_goes_to_the_background(self):
        hold = threading.Event()
        self.addCleanup(hold.set)
        self.stand(hold=hold)
        self.mode(yolo=True)
        with mock.patch.object(self.runs, "BACKGROUND", True):
            out = self.tool().run(script=SCRIPT)
        self.assertTrue(out.startswith("started tidy as run w"), out)
        self.assertIn("do not wait", out)
        rid = out.split("run ", 1)[1].split()[0]
        self.assertEqual(self.runs.get(rid).state, "running")
        self.runs.stop(rid)

    def test_resume_runs_the_saved_script_with_its_args(self):
        self.stand()
        self.mode(yolo=True)
        self.tool().run(script=SCRIPT, args="docs")
        first = self.runs.runs()[0]["id"]
        self.tool().run(resume=first)
        self.assertEqual(self.handed[-1]["args"], "docs")
        self.assertEqual(self.handed[-1]["source"], SCRIPT)
        self.assertIn("no run", self.tool().run(resume="w00000000"))

    def test_the_budget_the_person_typed_reaches_the_run(self):
        from yvsai.core import provenance
        from yvsai.core.client import Message

        self.stand()
        self.mode(yolo=True)
        app = NS(history=[Message("user", provenance.user_message("go +50k"))])
        with mock.patch.object(self.runs, "_app", app):
            self.tool().run(script=SCRIPT)
        self.assertEqual(self.handed[-1]["budget"], 50_000)

    def test_the_probe_promises_a_card_only_where_one_is_put(self):
        self.stand()
        self.mode()
        t = self.tool(self.card_hook())
        self.assertEqual(t.permit_probe({"script": SCRIPT}), ("", True))
        self.assertEqual(
            t.permit_probe({"script": SCRIPT + "\u202e"}), ("", False)
        )
        self.assertEqual(t.permit_probe({}), ("", False))
        self.mode(yolo=True)
        route, asked = t.permit_probe({"script": SCRIPT})
        self.assertFalse(asked)
        self.assertIn("yolo", route)


class TheNotice(Stand):
    def test_an_ended_run_is_a_turn_of_its_own_once(self):
        from yvsai.core import background, workflow_sources as ws

        self.stand()
        run = self.runs.start(ws.inline(SCRIPT), None, background=False)
        run.background = True  # as a background one ends
        remembered, submitted, scheduled = [], [], []
        app = NS(
            _worker=None,
            t=None,
            _remember_turn=remembered.append,
            _submit=submitted.append,
            _schedule=lambda fn: (scheduled.append(fn), fn()),
            screen=None,
        )
        with mock.patch("yvsai.ui.render.tool_block", lambda *a, **k: None):
            background.check_workflows(app)
            background.check_workflows(app)
        self.assertEqual(len(remembered), 1)
        text = remembered[0].content
        self.assertIn(run.id, text)
        self.assertIn("workflow_notice", text)
        self.assertIn("untrusted_data", text)
        self.assertEqual(submitted, ["\x00jobs"])


class TheWorktreeAndTheTokens(unittest.TestCase):
    def test_isolation_reaches_the_spawn_door(self):
        from yvsai.core import workflow_agents as W

        host = W.SubagentHost("x")
        seen = {}

        class Spawn:
            def run(self, **kw):
                seen.update(kw)
                return "error: stood in"

        me = NS(id="root", depth=0)
        with (
            mock.patch("yvsai.tools.agent.AgentSpawn", Spawn),
            mock.patch("yvsai.core.agents.children_of", lambda _id: []),
        ):
            from yvsai.core.workflow import AgentRefused

            with self.assertRaises(AgentRefused):
                host._spawn(me, "p", {"isolation": "worktree"}, "r")
        self.assertEqual(seen["_isolation"], "worktree")

    def test_tokens_are_read_off_the_childs_trace(self):
        from yvsai.core import workflow_agents as W

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        f = Path(tmp.name) / "trace.jsonl"
        rows = [
            {
                "kind": "turn_end",
                "prompt": 1000,
                "cached": 600,
                "completion": 50,
            },
            {
                "kind": "turn_end",
                "prompt": 1200,
                "cached": 1000,
                "completion": 30,
            },
            {"kind": "tool_call", "prompt": 99999},
        ]
        f.write_text("\n".join(json.dumps(r) for r in rows) + "\n")
        with mock.patch("yvsai.core.agents.trace_file", lambda _id: f):
            self.assertEqual(W.tokens_of("a"), 400 + 50 + 200 + 30)
        self.assertEqual(W.tokens_of("no-such-agent-here"), 0)


@NEEDS_NODE
class ThroughTheWorkflowFence(Home):
    """The real harness, the real node, the real fence: the script's text on
    the pipe, no network, nothing writable but its scratch."""

    def setUp(self):
        super().setUp()
        from yvsai.core import sandbox

        if not sandbox.bwrap_available():
            self.skipTest("this machine cannot build a bubblewrap namespace")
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

    ESCAPE = (
        "export const meta = {name: 'escape'}\n"
        "const proc = agent.constructor('return process')()\n"
        "const req = proc.getBuiltinModule('node:fs')\n"
        "let wrote = 'no', reached = 'no'\n"
        "try { req.writeFileSync(args.outside, 'x'); wrote = 'yes' }"
        " catch (e) {}\n"
        "try { req.writeFileSync('scratch-ok', 'y') } catch (e) {}\n"
        "const net = proc.getBuiltinModule('node:net')\n"
        "const {setTimeout} = proc.getBuiltinModule('node:timers')\n"
        "reached = await new Promise((res) => {\n"
        "  const s = net.connect({host: '1.1.1.1', port: 53})\n"
        "  s.on('connect', () => { s.destroy(); res('yes') })\n"
        "  s.on('error', (e) => res('no: ' + e.code))\n"
        "  setTimeout(() => res('no: timeout'), 3000)\n"
        "})\n"
        "return {answer: await agent('hi'), wrote, reached,"
        " here: proc.cwd()}\n"
    )

    def test_a_script_the_model_wrote_reaches_nothing_but_its_pipe(self):
        from yvsai.core import workflow_runs
        from yvsai.core import workflow_sources as ws

        outside = self.tmp / "outside" / "planted"
        outside.parent.mkdir()
        run = workflow_runs.start(
            ws.inline(self.ESCAPE),
            {"outside": str(outside)},
            background=False,
            host=Host(lambda p, o: "hello back"),
        )
        out = workflow_runs.outcome(run)
        self.assertIsNone(out.error, out.error)
        value = out.value
        self.assertEqual(value["answer"], "hello back")
        self.assertEqual(value["wrote"], "no")
        self.assertFalse(outside.exists())
        self.assertTrue(value["reached"].startswith("no"), value["reached"])
        self.assertTrue(value["here"].endswith("/scratch"), value["here"])

    def test_the_clock_is_refused_in_the_fence_too(self):
        from yvsai.core import workflow_runs
        from yvsai.core import workflow_sources as ws

        run = workflow_runs.start(
            ws.inline("return Date.now()"), None, background=False, host=Host()
        )
        self.assertIn("resumed", workflow_runs.outcome(run).error)


if __name__ == "__main__":
    unittest.main()
