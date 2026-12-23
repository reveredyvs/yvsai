"""`/workflows`: the runs, what can be run, the size and the switch."""

from __future__ import annotations

import io
import json
import re
from types import SimpleNamespace as NS
from unittest import mock

from tests.pluginrig import Rig
from yvsai import commands

commands.load()

_ANSI = re.compile(r"\x1b\[[0-9;]*m")


class _Cmd(Rig):
    def setUp(self):
        super().setUp()
        from yvsai.core import workflow_runs
        from yvsai.core import workflow_sources as ws
        from yvsai.tools.permissions import approvals
        from yvsai.ui import render, theme

        self.wr = workflow_runs
        self.ws = ws
        workflow_runs.forget_all()
        self.addCleanup(workflow_runs.forget_all)
        patch = mock.patch.object(ws, "index", ws.Index())
        patch.start()
        self.addCleanup(patch.stop)
        prev = approvals.session_mode
        self.addCleanup(setattr, approvals, "session_mode", prev)
        approvals.session_mode = "yolo"
        self.buf = io.StringIO()
        self.addCleanup(render.set_sink, render._sink)
        render.set_sink(self.buf)
        cwd = mock.patch("os.getcwd", lambda: str(self.work))
        cwd.start()
        self.addCleanup(cwd.stop)
        self.app = NS(
            settings={"workflows": "on", "workflow_size": "moderate"},
            t=theme.get("fool", "night"),
            screen=None,
        )

    def cmd(self, arg=""):
        return commands.get("workflows").handler(self.app, arg)

    def said(self) -> str:
        return " ".join(_ANSI.sub("", self.buf.getvalue()).split())

    def put_run(self, rid="w0000aaaa", name="map", state="running", **kw):
        r = self.wr.Run(rid, name, "shipped", state=state, **kw)
        with self.wr._lock:
            self.wr._runs[rid] = r
        return r

    def saved_run(self, rid="w0000bbbb", name="map", kind="shipped"):
        from yvsai import paths

        d = paths.workflow_run_dir(rid)
        d.mkdir(parents=True, exist_ok=True)
        # A script the model wrote with no name of its own is "inline"
        # to the registry and names nothing in its meta.
        named = f"name: '{name}'" if name != "inline" else "description: 'd'"
        (d / "script.js").write_text(
            f"export const meta = {{{named}}}\nreturn 1\n"
        )
        (d / "args.json").write_text(json.dumps("src/"))
        (d / "meta.json").write_text(json.dumps({"name": name, "kind": kind}))
        (d / "journal.jsonl").write_text("")
        return rid


class TheSwitch(_Cmd):
    def test_off_on_and_ultrawork_go_through_the_one_door(self):
        from yvsai.core import workflow

        seen = []
        with mock.patch.object(
            workflow, "set_mode", lambda app, v: seen.append(v) or True
        ):
            for v in ("off", "on", "ultrawork"):
                self.cmd(v)
        self.assertEqual(seen, ["off", "on", "ultrawork"])

    def test_a_change_is_one_set_row(self):
        self.cmd("ultrawork")
        text = self.said()
        self.assertIn("Set", text)
        self.assertIn("on → ultrawork", text)

    def test_each_value_is_a_value_and_draws_no_card(self):
        cmd = commands.get("workflows")
        for arg in ("off", "on", "ultrawork", "size heavy"):
            self.assertTrue(cmd.switch(arg), arg)
        for arg in ("stop w1", "run map", "save w1", "size"):
            self.assertFalse(cmd.switch(arg), arg)


class TheSize(_Cmd):
    def test_a_size_is_saved_and_said_in_one_row(self):
        from yvsai.store import settings

        with mock.patch.object(settings, "save_settings") as save:
            self.cmd("size heavy")
        self.assertEqual(self.app.settings["workflow_size"], "heavy")
        save.assert_called_once()
        self.assertIn("workflow_size", self.said())
        self.assertIn("moderate → heavy", self.said())

    def test_the_tool_is_described_with_the_new_size(self):
        from yvsai.tools.registry import registry
        from yvsai.tools.workflow_tool import WorkflowRun

        tool = WorkflowRun()
        with (
            mock.patch.dict(registry.tools, {"workflow_run": tool}),
            mock.patch("yvsai.store.settings.save_settings"),
            mock.patch(
                "yvsai.core.workflow.setting",
                lambda name, fb: self.app.settings.get(name, fb),
            ),
        ):
            self.cmd("size light")
            self.assertIn("fewer than 15 agents", tool.description)

    def test_a_size_that_is_none_is_refused_and_nothing_moves(self):
        self.cmd("size huge")
        self.assertEqual(self.app.settings["workflow_size"], "moderate")
        self.assertIn("light, moderate or heavy", self.said())


class StopAndSave(_Cmd):
    def test_stop_ends_a_running_run(self):
        live = mock.MagicMock()
        r = self.put_run()
        r._run = live
        self.cmd("stop w0000aaaa")
        live.stop.assert_called_once()
        self.assertIn("w0000aaaa", self.said())

    def test_stop_of_nothing_running_says_so(self):
        self.put_run(state="done")
        self.cmd("stop w0000aaaa")
        self.assertIn("is not running", self.said())
        self.cmd("stop")
        self.assertIn("/workflows stop <run id>", self.said())

    def test_save_keeps_the_runs_script_as_the_persons_own(self):
        rid = self.saved_run(name="inline")
        self.cmd(f"save {rid} tidy")
        mine = self.paths.user_workflows_dir() / "tidy.js"
        self.assertTrue(mine.is_file())
        self.assertIn("return 1", mine.read_text())
        self.assertIn("tidy", [e.name for e in self.ws.index.entries])

    def test_save_says_the_name_it_runs_by(self):
        rid = self.saved_run(name="audit")
        self.cmd(f"save {rid} mine")
        self.assertIn("/audit", self.said())

    def test_save_takes_the_runs_own_name_where_none_is_given(self):
        rid = self.saved_run(name="audit")
        self.cmd(f"save {rid}")
        self.assertTrue(
            (self.paths.user_workflows_dir() / "audit.js").is_file()
        )

    def test_save_never_writes_over_another_workflow(self):
        mine = self.paths.user_workflows_dir()
        mine.mkdir(parents=True, exist_ok=True)
        (mine / "tidy.js").write_text("something else")
        rid = self.saved_run()
        self.cmd(f"save {rid} tidy")
        self.assertEqual((mine / "tidy.js").read_text(), "something else")
        self.assertIn("already", self.said())

    def test_save_refuses_a_name_that_is_a_path(self):
        rid = self.saved_run()
        for bad in ("../x", "a/b", ".hidden"):
            self.buf.truncate(0)
            self.cmd(f"save {rid} {bad}")
            self.assertIn("a name", self.said())
        self.assertEqual(
            list(self.paths.user_workflows_dir().glob("*.js")), []
        )

    def test_an_unknown_run_is_said(self):
        self.cmd("save w00000000")
        self.assertIn("no run w00000000", self.said())


class RunAndResume(_Cmd):
    def start(self):
        got = {}

        def start(src, args=None, **kw):
            got.update(src=src, args=args, **kw)
            return self.wr.Run(
                "w0000cccc", src.name, src.kind, background=True
            )

        return got, mock.patch.object(self.wr, "start", start)

    def test_run_starts_a_named_one_as_the_persons_with_its_budget(self):
        got, patch = self.start()
        with patch:
            self.cmd("run map the renderer +100k")
        self.assertEqual(got["src"].name, "map")
        self.assertEqual(got["args"], "the renderer +100k")
        self.assertEqual(got["by"], "person")
        self.assertEqual(got["budget"], 100_000)
        self.assertIn("w0000cccc", self.said())
        self.assertIn("/workflows stop w0000cccc", self.said())

    def test_run_of_a_name_that_is_none_names_what_is(self):
        got, patch = self.start()
        with patch:
            self.cmd("run nothing-here")
        self.assertEqual(got, {})
        self.assertIn("review-changes", self.said())

    def test_resume_replays_the_runs_own_journal(self):
        rid = self.saved_run()
        got, patch = self.start()
        with patch:
            self.cmd(f"resume {rid}")
        self.assertEqual(got["resume"], rid)
        self.assertEqual(got["journal_from"], [])
        self.assertEqual(got["args"], "src/")
        self.assertEqual(got["by"], "person")
        # A resumed script is the run's saved text: a stranger's,
        # fenced.
        self.assertIn(got["src"].kind, self.ws.STRANGERS)

    def test_plan_mode_and_workflows_off_start_nothing(self):
        from yvsai.tools.permissions import approvals

        got, patch = self.start()
        approvals.session_mode = "plan"
        with patch:
            self.cmd("run map")
        self.assertEqual(got, {})
        self.assertIn("plan mode", self.said())
        approvals.session_mode = "yolo"
        self.app.settings["workflows"] = "off"
        with patch:
            self.cmd("run map")
        self.assertEqual(got, {})
        self.assertIn("/workflows on", self.said())

    def test_a_repositorys_script_is_shown_first(self):
        repo = self.work / ".yvsai" / "workflows"
        repo.mkdir(parents=True)
        (repo / "ship.js").write_text(
            "export const meta = {name: 'ship', description: 'Ship it'}\n"
        )
        asked = []
        self.app._workflow_shown = lambda name, args: asked.append(name)
        got, patch = self.start()
        with patch:
            self.cmd("run ship")
        self.assertEqual(asked, ["ship"])
        self.assertEqual(got, {})


class TheDialog(_Cmd):
    def spec(self):
        from yvsai.commands import workflows

        return workflows._spec(self.app)

    def test_four_tabs_in_order(self):
        self.assertEqual(
            [name for name, _rows in self.spec().tabs],
            ["Runs", "Available", "Size", "Mode"],
        )

    def tab(self, name):
        return dict(self.spec().tabs)[name]

    @staticmethod
    def page_lines(row) -> list[str]:
        """What a run's page can send: the line of each of its rows."""
        return [
            r.line(r.key)
            for _n, rows in row.page().tabs
            for r in rows
            if r.line is not None
        ]

    def test_a_running_run_says_where_it_is_and_can_be_stopped(self):
        import time

        self.saved_run(rid="w0000aaaa")
        self.put_run(
            phase="Verify",
            agents_done=4,
            agents_running=2,
            tokens=12_000,
            budget=500_000,
            started=time.time() - 80,
        )
        row = self.tab("Runs")[0]
        said = row.said()
        for word in (
            "running",
            "Verify",
            "4 done",
            "2 running",
            "12k of 500k",
            "1m20s",
        ):
            self.assertIn(word, said)
        lines = self.page_lines(row)
        self.assertEqual(lines[0], "/workflows stop w0000aaaa")
        self.assertIn("/workflows save w0000aaaa", lines)

    def test_an_ended_run_with_its_folder_can_be_resumed(self):
        rid = self.saved_run()
        self.put_run(rid=rid, state="failed")
        row = self.tab("Runs")[0]
        lines = self.page_lines(row)
        self.assertIn(f"/workflows resume {rid}", lines)
        self.assertNotIn(f"/workflows stop {rid}", lines)

    def test_no_run_is_said_and_is_no_row(self):
        spec = self.spec()
        self.assertEqual(dict(spec.tabs)["Runs"], [])
        self.assertIn("no run yet", spec.subtitle)
        self.assertIn("/<name>", spec.about)

    def test_every_available_workflow_runs_by_its_typed_line(self):
        rows = {r.key: r for r in self.tab("Available")}
        for name in ("review-changes", "deep-research", "fix-tests", "map"):
            self.assertIn(name, rows)
            self.assertEqual(rows[name].line(name), f"/workflows run {name}")
            self.assertIn("ships with yvsai", rows[name].said())

    def test_size_and_mode_compose_their_typed_lines(self):
        size = self.tab("Size")[0]
        self.assertEqual(size.value(), "moderate")
        self.assertEqual(size.line("heavy"), "/workflows size heavy")
        mode = self.tab("Mode")[0]
        self.assertEqual(mode.value(), "on")
        self.assertEqual(mode.line("off"), "/workflows off")

    def test_every_line_it_can_send_is_a_command_it_declares(self):
        from tests.test_command_dialogs import composed

        self.saved_run()
        self.put_run()
        self.put_run(rid="w0000bbbb", state="done")
        lines = composed(self.spec())
        self.assertTrue(lines)
        for line in lines:
            cmd = commands.named(line)
            self.assertIsNotNone(cmd, line)
            self.assertFalse(commands.opens_dialog(line), line)
            arg = line.split(None, 1)[1] if " " in line else ""
            canon, _a, known = commands.resolve(cmd, arg)
            self.assertTrue(known, line)
            self.assertIsNotNone(canon, line)

    def test_with_no_screen_the_bare_form_lists_the_runs(self):
        self.put_run(phase="Scan")
        self.cmd("")
        self.assertIn("map", self.said())
        self.assertIn("Scan", self.said())


class TheNotice(_Cmd):
    def test_a_run_the_person_started_is_never_the_models(self):
        from yvsai.core.harness import workflow_notice

        mine = workflow_notice(
            run_id="w1",
            name="map",
            state="done",
            elapsed=3,
            result="",
            by="person",
        )
        theirs = workflow_notice(
            run_id="w1", name="map", state="done", elapsed=3, result=""
        )
        self.assertIn("the user started", mine)
        self.assertNotIn("you started", mine)
        self.assertIn("you started", theirs)


class OnTheScreen(_Cmd):
    """The dialog on a real `Screen` at 80 columns: Tab reaches each tab, Enter
    on an available workflow sends its typed line, and on a run its page opens
    and none runs on the press."""

    def setUp(self):
        super().setUp()
        from tests.test_dialog import _Dialog

        self.d = _Dialog("setUp")
        self.d.COLS, self.d.ROWS = 80, 24
        self.d.setUp()
        self.addCleanup(self.d.doCleanups)
        self.app.screen = self.d.sc

    def test_tab_and_enter_send_the_typed_line(self):
        from tests.test_dialog import press

        self.cmd("")
        sc = self.d.sc
        self.assertEqual(sc.dialog.spec.title, "Workflows")
        press(sc, "tab")
        keys = [r.key for r in sc.dialog.rows()]
        self.assertIn("review-changes", keys)
        while sc.dialog.current().key != "map":
            press(sc, "down")
        press(sc, "enter")
        self.assertEqual(self.d.sent, ["/workflows run map"])

    def test_a_runs_stop_is_a_second_press(self):
        from tests.test_dialog import press

        self.put_run(phase="Read")
        self.cmd("")
        sc = self.d.sc
        press(sc, "enter")
        self.assertEqual(self.d.sent, [])
        press(sc, "enter")
        self.assertEqual(self.d.sent, ["/workflows stop w0000aaaa"])

    def test_it_fits_80_columns(self):
        from yvsai.ui import render

        self.put_run(phase="Verify", agents_done=4, agents_running=2)
        self.cmd("")
        rows = self.d.grid()
        text = "\n".join(rows)
        self.assertIn("Runs", text)
        self.assertIn("map", text)
        for r in rows:
            self.assertLessEqual(render.visible_len(r.rstrip()), 80)


class SetHandsItOver(_Cmd):
    """`/set workflows` and `/set workflow_size` put the change in force
    through the same doors, not only in the file."""

    def test_set_workflows_goes_through_set_mode(self):
        from yvsai.core import workflow

        seen = []
        with mock.patch.object(
            workflow, "set_mode", lambda app, v: seen.append(v)
        ):
            commands.get("set").handler(self.app, "workflows off")
        self.assertEqual(seen, ["off"])

    def test_set_workflow_size_describes_the_tool_again(self):
        from yvsai.commands import workflows

        seen = []
        with mock.patch.object(
            workflows, "_size", lambda app, v: seen.append(v)
        ):
            commands.get("set").handler(self.app, "workflow_size light")
        self.assertEqual(seen, ["light"])
