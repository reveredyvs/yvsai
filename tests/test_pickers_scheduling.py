"""`/cron`, `/loop`, `/workflows` and `/security` on the picker kit."""

from __future__ import annotations

import io
import os
import shutil
import tempfile
from pathlib import Path
from types import SimpleNamespace as NS
from unittest import mock

from tests import sandbox_home
from tests.dialog_rig import Rig, press, wait_for
from yvsai import commands, paths
from yvsai.ui import dialog as D
from yvsai.ui import render, theme
from yvsai.ui.render import visible_len

commands.load()

NOW = 1_756_200_000.0


def run(name: str, app, arg: str = ""):
    return commands.get(name).handler(app, arg)


class _Screen(Rig):
    """A real Screen at 100 columns, a throwaway home and a scope of its own,
    so a task or a finding written here is written nowhere else."""

    def setUp(self):
        super().setUp()
        self.home = Path(tempfile.mkdtemp(prefix="yvsai-pick-sched-"))
        self.addCleanup(shutil.rmtree, self.home, ignore_errors=True)
        sandbox_home(self, self.home)
        was = paths.current_scope()
        paths.set_current_scope("pick-sched")
        self.addCleanup(paths.set_current_scope, was)
        env = mock.patch.dict(os.environ, {"YVSAI_SCOPE": "pick-sched"})
        env.start()
        self.addCleanup(env.stop)

    def app(self, **kw):
        base = dict(
            settings={},
            t=theme.get("fool", "night"),
            screen=self.sc,
            remote=None,
            cron=None,
        )
        base.update(kw)
        return NS(**base)

    def text(self) -> str:
        return "\n".join(self.grid())

    def labels(self) -> list[str]:
        return [r.label for r in self.sc.dialog.rows()]

    def to(self, label: str) -> None:
        """Move the highlight to the row labelled `label`."""
        rows = self.sc.dialog.rows()
        want = next(i for i, r in enumerate(rows) if r.label == label)
        here = self.sc.dialog.sel
        press(self.sc, *(["down"] * (want - here) or ["up"] * (here - want)))
        self.assertEqual(self.sc.dialog.current().label, label)

    def fits(self) -> None:
        rows = self.grid()
        text = "\n".join(rows)
        self.assertNotIn("too small", text)
        for r in rows:
            self.assertLessEqual(visible_len(r.rstrip()), self.cols, r)


class _Printed:
    """What a bare form prints with nothing to open a dialog on."""

    def setUp(self):
        super().setUp()
        self.out = io.StringIO()
        prev = render._sink
        render.set_sink(self.out)
        self.addCleanup(render.set_sink, prev)

    def printed(self) -> str:
        return " ".join(self.out.getvalue().split())


# -- /cron ------------------------------------------------------------------


class _Cron(_Screen):
    def add(self, name="nightly", schedule="every 2h", by="user", **kw):
        from yvsai.store import cron as store

        return store.save(
            name, schedule, "tidy the build folder", by=by, now=NOW, **kw
        )

    def open(self, **kw):
        self.cron_app = self.app(**kw)
        run("cron", self.cron_app)
        self.assertTrue(self.sc.dialog.is_open)


class CronTheList(_Cron):
    def test_title_count_and_search_in_words(self):
        self.add()
        self.add("weekly", "0 9 * * 1")
        self.open()
        top = self.grid()
        self.row_with(top, "Scheduled tasks")
        self.row_with(top, "2 tasks")
        self.row_with(top, "Search tasks…")
        self.assertNotIn("┌╴cron╶", "\n".join(top))

    def test_a_task_is_its_name_its_switch_and_when(self):
        self.add()
        self.open()
        line = self.row_with(self.grid(), "nightly")
        self.assertIn("● on", line)
        self.assertIn("every 2h", line)
        self.assertIn("›", line, "a task opens its page")
        text = self.text()
        self.assertIn("Last run: never run.", text)
        self.assertIn("Mode yolo, sandbox workspace.", text)

    def test_the_rows_after_the_tasks(self):
        self.add()
        self.open()
        self.assertEqual(
            self.labels(), ["nightly", "Add a task", "Runs and health"]
        )

    def test_space_switches_a_task_off_by_its_typed_line(self):
        self.add()
        self.open()
        press(self.sc, "space")
        self.assertEqual(self.sent, ["/cron off nightly"])
        self.assertIn("○ off", self.row_with(self.grid(), "nightly"))
        self.assertTrue(self.sc.dialog.is_open)

    def test_runs_and_health_is_the_list_panel(self):
        self.open()
        self.to("Runs and health")
        press(self.sc, "enter")
        self.assertEqual(self.sent, ["/cron list"])
        self.assertFalse(self.sc.dialog.is_open)

    def test_the_disk_is_read_as_it_opens_never_on_a_frame(self):
        from yvsai.store import cron as store

        self.add()
        self.open()
        with (
            mock.patch.object(store, "all_tasks", side_effect=AssertionError),
            mock.patch.object(store, "load", side_effect=AssertionError),
            mock.patch.object(store, "last", side_effect=AssertionError),
        ):
            self.grid()
            press(self.sc, "down", "up")
            self.grid()


class CronATasksPage(_Cron):
    def open_task(self, by="user"):
        self.add(by=by)
        self.open()
        press(self.sc, "enter")
        self.assertEqual(self.sc.dialog.depth(), 2)

    def test_enter_opens_its_page_with_its_facts(self):
        self.open_task()
        text = self.text()
        self.assertIn("Scheduled tasks › nightly", text)
        for fact in ("When", "every 2h", "Next", "Last run", "never run"):
            self.assertIn(fact, text)
        self.assertIn("tidy the build folder", text)
        self.assertIn("Esc to go back", text)

    def test_its_rows_in_order(self):
        self.open_task()
        self.assertEqual(
            self.labels(),
            [
                "Run now",
                "Fires on schedule",
                "Mode",
                "Sandbox",
                "Run log",
                "Export",
                "Remove…",
                "Back",
            ],
        )

    def test_keep_is_offered_only_for_a_task_that_expires(self):
        self.open_task(by="model")
        self.assertIn("Keep", self.labels())
        press(self.sc, "keep", "enter")
        self.assertEqual(self.sent, ["/cron keep nightly"])

    def test_esc_comes_back_to_the_task(self):
        self.add("alpha")
        self.add()
        self.open()
        press(self.sc, "down", "enter")
        self.assertEqual(self.sc.dialog.depth(), 2)
        press(self.sc, "escape")
        self.assertEqual(self.sc.dialog.depth(), 1)
        self.assertEqual(self.sc.dialog.current().key, "nightly")
        self.row_with(self.grid(), "❯ nightly")

    def test_run_now_is_the_typed_line_and_stays_open(self):
        self.open_task()
        press(self.sc, "enter")
        self.assertEqual(self.sent, ["/cron run nightly"])
        self.assertTrue(self.sc.dialog.is_open)

    def test_the_switch_on_the_page_and_the_list_agree(self):
        self.open_task()
        self.to("Fires on schedule")
        press(self.sc, "enter")
        self.assertEqual(self.sent, ["/cron off nightly"])
        press(self.sc, "escape")
        self.assertIn("○ off", self.row_with(self.grid(), "nightly"))

    def test_mode_steps_by_its_typed_line(self):
        self.open_task()
        self.to("Mode")
        press(self.sc, "right")
        self.assertEqual(self.sent, ["/cron mode nightly manual"])
        self.assertIn("manual", self.row_with(self.grid(), "Mode"))

    def test_a_fence_taken_off_asks_first(self):
        self.open_task()
        self.to("Sandbox")
        press(self.sc, "enter")
        values = [v for v, _l in self.sc.dialog.items()]
        self.assertEqual(values, ["off", "workspace", "readonly"])
        press(self.sc, "up", "enter")
        self.assertTrue(wait_for(lambda: self.sc._ask is not None))
        self.assertEqual(self.sent, [])
        self.assertIn("anywhere you can", self.sc._ask[0].question)
        self.sc._resolve_ask([([D.KEEP], "")])
        self.assertTrue(wait_for(lambda: self.sc._ask is None))
        self.assertEqual(self.sent, [])
        self.assertIn("workspace", self.row_with(self.grid(), "Sandbox"))

    def test_a_tighter_fence_needs_no_card(self):
        self.open_task()
        self.to("Sandbox")
        press(self.sc, "right")
        self.assertEqual(self.sent, ["/cron sandbox nightly readonly"])

    def test_log_and_export_open_panels_and_close(self):
        for label, line in (
            ("Run log", "/cron log nightly"),
            ("Export", "/cron export nightly"),
        ):
            with self.subTest(label):
                self.sent.clear()
                self.open_task()
                self.to(label)
                press(self.sc, "enter")
                self.assertEqual(self.sent, [line])
                self.assertFalse(self.sc.dialog.is_open)
                from yvsai.store import cron as store

                store.remove("nightly")

    def test_remove_is_the_typed_line_and_closes(self):
        self.open_task()
        self.to("Remove…")
        press(self.sc, "enter")
        self.assertEqual(self.sent, ["/cron rm nightly"])
        self.assertFalse(self.sc.dialog.is_open)
        self.assertIn("rm", commands.get("cron").confirm)

    def test_back_goes_back(self):
        self.open_task()
        self.to("Back")
        press(self.sc, "enter")
        self.assertEqual(self.sc.dialog.depth(), 1)


class CronAddATask(_Cron):
    def open_form(self):
        self.open()
        self.to("Add a task")
        press(self.sc, "enter")
        self.assertEqual(self.sc.dialog.depth(), 2)

    def test_the_form_in_words(self):
        self.open_form()
        self.assertEqual(
            self.labels(),
            ["Name", "When", "What it does", "Schedule it", "Back"],
        )
        self.assertIn("Scheduled tasks › Add a task", self.text())

    def test_when_is_checked_by_the_grammar_that_reads_it(self):
        self.open_form()
        self.to("When")
        press(self.sc, "enter", "daily 9", "enter")
        self.assertIn(
            "not a schedule", " ".join(self.sc.dialog.error.values())
        )
        self.assertEqual(self.sent, [])

    def test_a_filled_form_sends_one_add_line_and_closes(self):
        self.open_form()
        press(self.sc, "enter", "nightly", "enter")
        press(self.sc, "down", "enter", "every 2h", "enter")
        press(self.sc, "down", "enter", "tidy  up", "enter")
        press(self.sc, "down")
        self.assertIn("/cron add nightly every 2h :tidy up", self.text())
        press(self.sc, "enter")
        self.assertEqual(self.sent, ["/cron add nightly every 2h :tidy up"])
        self.assertFalse(self.sc.dialog.is_open)

    def test_an_empty_form_sends_nothing(self):
        self.open_form()
        self.to("Schedule it")
        press(self.sc, "enter")
        self.assertEqual(self.sent, [])


class CronWithNoDialog(_Printed, _Cron):
    def test_no_screen_prints_the_tasks(self):
        run("cron", self.app(screen=None))
        self.assertIn(
            "no scheduled tasks — /cron add <name> <when> :<what>",
            self.printed(),
        )

    def test_the_phone_gets_the_panel_and_no_dialog(self):
        shown = []
        screen = NS(
            dialog=NS(open=lambda _s: self.fail("opened")),
            show_aside=lambda *a, **k: shown.append(k),
        )
        run("cron", self.app(screen=screen, _no_dialog=True))
        self.assertEqual([t[0] for t in shown[0]["tabs"]][:1], ["tasks"])

    def test_the_typed_forms_are_unchanged(self):
        self.add()
        a = self.app(screen=None)
        run("cron", a, "off nightly")
        run("cron", a, "mode nightly manual")
        from yvsai.store import cron as store

        t = store.load("nightly")
        self.assertFalse(t.enabled)
        self.assertEqual(t.mode, "manual")
        self.assertIn("nightly is paused", self.printed())


class CronFits(_Cron):
    COLS, ROWS = 80, 24

    def test_eighty_columns(self):
        self.add()
        self.add("a-task-with-a-long-name-for-its-column", "0 9 * * 1-5")
        self.open()
        self.fits()
        press(self.sc, "enter")
        self.fits()


class CronFitsWide(CronFits):
    COLS, ROWS = 120, 34


class CronFitsSmall(CronFits):
    COLS, ROWS = 60, 14


# -- /loop ------------------------------------------------------------------


class _Loop(_Screen):
    def setUp(self):
        super().setUp()
        for target, value in (
            ("yvsai.commands.loop._provider_models", lambda _a: ["p:a"]),
            ("yvsai.store.goals.current", lambda _s: self.goal),
        ):
            p = mock.patch(target, value)
            p.start()
            self.addCleanup(p.stop)
        self.goal = None

    def open(self, loop=None, **kw):
        app = self.app(
            loop=loop or NS(active=False), _goal_scope=lambda: "x", **kw
        )
        run("loop", app)
        self.assertTrue(self.sc.dialog.is_open)
        return app


class LoopTheForm(_Loop):
    def test_title_and_rows_in_words(self):
        self.open()
        self.row_with(self.grid(), "Loop")
        self.row_with(self.grid(), "not running")
        self.assertEqual(
            self.labels(),
            [
                "Kind",
                "Length",
                "Run in yolo",
                "Works toward",
                "Start the loop",
                "Checker",
            ],
        )
        self.assertNotIn("┌╴loop╶", self.text())
        self.row_with(self.grid(), "Search fields…")

    def test_it_opens_on_the_want(self):
        self.open()
        self.assertEqual(self.sc.dialog.current().label, "Works toward")
        # Nothing written and no goal open: the kit's word for empty.
        self.assertIn("—", self.row_with(self.grid(), "❯ Works toward"))

    def test_an_empty_want_with_a_goal_open_is_the_goal(self):
        self.goal = NS(text="ship it")
        self.open()
        line = self.row_with(self.grid(), "❯ Works toward")
        self.assertIn("the open goal", line)

    def test_a_kind_is_a_word_and_its_sentence_follows_it(self):
        self.open()
        self.to("Kind")
        line = self.row_with(self.grid(), "❯ Kind")
        self.assertIn("‹ plain ›", line)
        self.assertNotIn("—", line)
        self.assertIn("marked done", self.text())
        press(self.sc, "right")
        self.assertIn("‹ smart ›", self.row_with(self.grid(), "❯ Kind"))
        self.assertIn("checker reviews", self.text())
        self.assertEqual(self.sent, [], "a field sends nothing")

    def test_start_says_the_line_it_will_send(self):
        self.open()
        self.to("Works toward")
        press(self.sc, "enter", "fix the build", "enter")
        self.to("Start the loop")
        self.assertIn("/loop :fix the build", self.text())
        press(self.sc, "enter")
        self.assertEqual(self.sent, ["/loop :fix the build"])
        self.assertFalse(self.sc.dialog.is_open)

    def test_with_no_goal_and_no_want_start_says_why(self):
        self.open()
        self.to("Start the loop")
        self.assertIn("No goal is open", self.text())
        press(self.sc, "enter")
        self.assertEqual(self.sent, [])

    def test_a_length_is_read_by_the_grammar(self):
        self.open()
        self.to("Length")
        press(self.sc, "enter")
        items = [lb for _v, lb in self.sc.dialog.items()]
        self.assertEqual(items[0], "no limit")
        self.assertEqual(items[-1], "write a value…")
        press(self.sc, *["down"] * (len(items) - 1), "enter", "soon", "enter")
        self.assertIn("time", self.sc.dialog.error)
        self.sc.dialog.entry.text = ""
        press(self.sc, "1h30m", "enter")
        self.assertIn("1h30m", self.row_with(self.grid(), "Length"))

    def test_the_checker_is_its_typed_line(self):
        self.open()
        self.to("Checker")
        press(self.sc, "right")
        self.assertEqual(self.sent, ["/loop checker p:a"])
        self.assertTrue(self.sc.dialog.is_open)


class LoopRunning(_Loop):
    def running(self):
        return NS(
            active=True,
            smart=True,
            endless=False,
            iterations=3,
            want="fix the\x1b[31m build\nnow",
            deadline=None,
            paused=False,
            on_goal=False,
            remaining=lambda _now: None,
        )

    def test_the_list(self):
        self.goal = NS(text="the build is green")
        self.open(self.running())
        top = self.grid()
        self.row_with(top, "Loop")
        self.row_with(top, "running · smart · 3 turns")
        self.assertEqual(
            self.labels(), ["Where it stands", "Stop the loop", "Checker"]
        )

    def test_where_it_stands_is_a_page_of_facts(self):
        self.goal = NS(text="the build is green")
        self.open(self.running())
        press(self.sc, "enter")
        text = self.text()
        self.assertIn("Loop › Where it stands", text)
        for fact in ("Kind", "smart", "Turns", "3", "Goal", "the build is"):
            self.assertIn(fact, text)
        self.assertIn("no limit", text)
        self.assertNotIn("\x1b", text)
        self.row_with(self.grid(), "fix the")
        self.assertIn("Esc to go back", text)
        press(self.sc, "escape")
        self.row_with(self.grid(), "❯ Where it stands")

    def test_stop_is_the_typed_line_and_closes(self):
        self.open(self.running())
        self.to("Stop the loop")
        press(self.sc, "enter")
        self.assertEqual(self.sent, ["/loop stop"])
        self.assertFalse(self.sc.dialog.is_open)


class LoopWithNoDialog(_Printed, _Loop):
    def test_no_screen_prints_the_status(self):
        self.open_printed(screen=None)

    def test_the_phone_prints_the_status(self):
        self.open_printed(_no_dialog=True)

    def open_printed(self, **kw):
        app = self.app(loop=NS(active=False), _goal_scope=lambda: "x", **kw)
        run("loop", app)
        self.assertFalse(self.sc.dialog.is_open)
        self.assertIn(
            "no loop is running — /loop [smart] [<time>] :<what you want>",
            self.printed(),
        )

    def test_the_typed_forms_are_unchanged(self):
        from yvsai.core import loop as loop_mod

        inv = loop_mod.parse_invocation("smart 2h yolo :fix it")
        self.assertTrue(inv.smart and inv.yolo)
        self.assertEqual((inv.duration, inv.want), (7200, "fix it"))


class LoopFits(_Loop):
    COLS, ROWS = 80, 24

    def test_eighty_columns(self):
        self.open()
        self.fits()
        self.sc.dialog.close()
        self.open(LoopRunning.running(self))
        self.fits()
        press(self.sc, "enter")
        self.fits()


class LoopFitsWide(LoopFits):
    COLS, ROWS = 120, 34


class LoopFitsSmall(LoopFits):
    COLS, ROWS = 60, 14


# -- /workflows -------------------------------------------------------------


class _Workflows(_Screen):
    def setUp(self):
        super().setUp()
        from yvsai.core import workflow_runs
        from yvsai.core import workflow_sources as ws

        self.wr = workflow_runs
        workflow_runs.forget_all()
        self.addCleanup(workflow_runs.forget_all)
        p = mock.patch.object(ws, "index", ws.Index())
        p.start()
        self.addCleanup(p.stop)
        work = self.home / "work"
        work.mkdir()
        cwd = mock.patch("os.getcwd", lambda: str(work))
        cwd.start()
        self.addCleanup(cwd.stop)

    def put_run(self, rid="w0000aaaa", name="map", state="running", **kw):
        r = self.wr.Run(rid, name, "shipped", state=state, **kw)
        with self.wr._lock:
            self.wr._runs[rid] = r
        return r

    def saved_run(self, rid):
        d = paths.workflow_run_dir(rid)
        d.mkdir(parents=True, exist_ok=True)
        (d / "script.js").write_text("export const meta = {name: 'map'}\n")
        (d / "args.json").write_text("null")
        (d / "meta.json").write_text('{"name": "map", "kind": "shipped"}')
        (d / "journal.jsonl").write_text("")

    def open(self, **kw):
        app = self.app(
            settings={"workflows": "on", "workflow_size": "moderate"}, **kw
        )
        run("workflows", app)
        self.assertTrue(self.sc.dialog.is_open)
        return app

    def tab_names(self):
        return [n for n, _r in self.sc.dialog.tabs()]


class WorkflowsTheList(_Workflows):
    def test_title_tabs_and_search_in_words(self):
        self.put_run(phase="Verify")
        self.put_run(rid="w0000bbbb", state="done")
        self.open()
        top = self.grid()
        self.row_with(top, "Workflows")
        self.row_with(top, "1 running · 2 runs")
        self.row_with(top, "Search workflows…")
        self.assertEqual(
            self.tab_names(), ["Runs", "Available", "Size", "Mode"]
        )

    def test_a_run_is_its_name_and_where_it_is(self):
        self.put_run(phase="Verify", agents_done=4, agents_running=2)
        self.open()
        line = self.row_with(self.grid(), "❯ map")
        self.assertIn("Verify", line)
        self.assertIn("4/6", line)
        self.assertIn("›", line)

    def test_running_runs_are_listed_first_under_their_heading(self):
        self.put_run(rid="w0000aaaa", state="done", started=200.0)
        self.put_run(rid="w0000bbbb", state="running", started=100.0)
        self.open()
        self.assertEqual(
            [r.key for r in self.sc.dialog.rows()], ["w0000bbbb", "w0000aaaa"]
        )
        text = self.text()
        self.assertIn("Running", text)
        self.assertIn("Ended", text)

    def test_no_run_says_how_one_arrives(self):
        self.open()
        self.assertEqual(self.sc.dialog.rows(), [])
        self.assertIn("Nothing here yet", self.text())
        self.assertIn("/<name>", self.text())
        press(self.sc, "enter")
        self.assertEqual(self.sent, [])

    def test_a_name_from_a_script_is_one_line(self):
        self.put_run(name="map\x1b[2J\nnow", phase="Read\nmore")
        self.open()
        text = self.text()
        self.assertNotIn("\x1b", text)
        self.row_with(self.grid(), "map")
        press(self.sc, "enter", "enter")
        self.assertEqual(self.sent, ["/workflows stop w0000aaaa"])


class WorkflowsARunsPage(_Workflows):
    def test_a_running_run_page_has_its_facts_and_stop_first(self):
        self.put_run(
            phase="Verify",
            agents_done=4,
            agents_running=2,
            tokens=12_000,
            budget=500_000,
        )
        self.saved_run("w0000aaaa")
        self.open()
        press(self.sc, "enter")
        text = self.text()
        self.assertIn("Workflows › map", text)
        self.assertIn("run w0000aaaa", text)
        for fact in ("State", "running", "Phase", "Verify", "Agents"):
            self.assertIn(fact, text)
        self.assertIn("4 done, 2 running", text)
        self.assertIn("12k of 500k", text)
        self.assertEqual(
            self.labels(), ["Stop the run", "Save its script", "Back"]
        )
        self.assertIn("Esc to go back", text)
        press(self.sc, "escape")
        self.assertEqual(self.sc.dialog.depth(), 1)
        self.row_with(self.grid(), "❯ map")

    def test_an_ended_run_with_its_folder_resumes_and_saves(self):
        self.put_run(state="failed")
        self.saved_run("w0000aaaa")
        self.open()
        press(self.sc, "enter")
        self.assertEqual(self.labels(), ["Resume", "Save its script", "Back"])
        press(self.sc, "down", "enter")
        self.assertEqual(self.sent, ["/workflows save w0000aaaa"])
        self.assertFalse(self.sc.dialog.is_open)

    def test_resume_is_its_typed_line(self):
        self.put_run(state="stopped")
        self.saved_run("w0000aaaa")
        self.open()
        press(self.sc, "enter", "enter")
        self.assertEqual(self.sent, ["/workflows resume w0000aaaa"])

    def test_an_ended_run_with_no_folder_only_goes_back(self):
        self.put_run(state="done")
        self.open()
        press(self.sc, "enter")
        self.assertEqual(self.labels(), ["Back"])
        press(self.sc, "enter")
        self.assertEqual(self.sc.dialog.depth(), 1)


class WorkflowsTheOtherTabs(_Workflows):
    def test_available_runs_by_its_typed_line_grouped_by_source(self):
        self.open()
        press(self.sc, "tab")
        rows = {r.key: r for r in self.sc.dialog.rows()}
        self.assertIn("map", rows)
        self.assertEqual(rows["map"].group, "Shipped with yvsai")
        self.assertIn("Shipped with yvsai", self.text())
        while self.sc.dialog.current().key != "map":
            press(self.sc, "down")
        press(self.sc, "enter")
        self.assertEqual(self.sent, ["/workflows run map"])
        self.assertFalse(self.sc.dialog.is_open)

    def test_size_and_mode_step_by_their_typed_lines(self):
        self.open()
        press(self.sc, "tab", "tab")
        self.assertEqual(self.labels(), ["Size"])
        press(self.sc, "right")
        self.assertEqual(self.sent, ["/workflows size heavy"])
        press(self.sc, "tab")
        self.assertEqual(self.labels(), ["Mode"])
        press(self.sc, "left")
        self.assertEqual(self.sent[-1], "/workflows off")


class WorkflowsWithNoDialog(_Printed, _Workflows):
    def test_no_screen_and_no_run_says_so(self):
        run("workflows", self.app(screen=None, settings={}))
        self.assertIn(
            "no workflow has run here — /workflows run <name> starts one",
            self.printed(),
        )

    def test_the_phone_lists_the_runs(self):
        self.put_run(phase="Scan")
        shown = []
        with mock.patch(
            "yvsai.commands.show_panel",
            lambda _a, title, rows, **_k: shown.append((title, rows)),
        ):
            run("workflows", self.app(_no_dialog=True, settings={}))
        self.assertFalse(self.sc.dialog.is_open)
        self.assertEqual(shown[0][0], "workflows")
        self.assertIn("map", " ".join(shown[0][1]))


class WorkflowsFits(_Workflows):
    COLS, ROWS = 80, 24

    def test_eighty_columns(self):
        self.put_run(phase="Verify", agents_done=4, agents_running=2)
        self.saved_run("w0000aaaa")
        self.open()
        self.fits()
        press(self.sc, "enter")
        self.fits()
        press(self.sc, "escape", "tab")
        self.fits()


class WorkflowsFitsWide(WorkflowsFits):
    COLS, ROWS = 120, 34


class WorkflowsFitsSmall(WorkflowsFits):
    COLS, ROWS = 60, 14


# -- /security --------------------------------------------------------------


def _finding(**kw):
    from yvsai.core.security import findings as F

    base = dict(
        id="",
        severity="high",
        file="src/api.py",
        line=42,
        title="SQL built from the request's id",
        why="the id is formatted into the query",
        fix="pass it as a parameter",
        source="review",
    )
    base.update(kw)
    return F.Finding(**base)


class _Security(_Screen):
    def setUp(self):
        super().setUp()
        from yvsai.core.security import findings as F

        self.store = F.Store("pick-sched")
        p = mock.patch("yvsai.commands.loop._provider_models", lambda _a: [])
        p.start()
        self.addCleanup(p.stop)
        plain = self.home / "plain"
        plain.mkdir()
        cwd = os.getcwd()
        self.addCleanup(os.chdir, cwd)
        os.chdir(plain)

    def open(self, **settings):
        st = {"security_review": False, "security_model": ""}
        st.update(settings)
        run("security", self.app(settings=st))
        self.assertTrue(self.sc.dialog.is_open)

    def seed(self):
        self.store.add(
            [
                _finding(title="low one", severity="low", found_at=1.0),
                _finding(title="high one", line=9, found_at=2.0),
                _finding(
                    title="medium one", severity="medium", line=3, found_at=3.0
                ),
                _finding(title="closed one", line=11, found_at=4.0),
            ]
        )
        self.store.dismiss("S4", "a fixture", "person")


class SecurityTheList(_Security):
    def test_title_count_tabs_and_search_in_words(self):
        self.seed()
        self.open()
        top = self.grid()
        self.row_with(top, "Security review")
        self.row_with(top, "3 open")
        self.row_with(top, "Search findings…")
        self.assertEqual(
            [n for n, _r in self.sc.dialog.tabs()], ["Findings", "Review"]
        )

    def test_findings_by_severity_then_the_closed(self):
        self.seed()
        self.open()
        rows = self.sc.dialog.rows()
        self.assertEqual(
            [(r.group, r.label) for r in rows],
            [
                ("High", "high one"),
                ("Medium", "medium one"),
                ("Low", "low one"),
                ("Dismissed", "closed one"),
            ],
        )
        line = self.row_with(self.grid(), "❯ high one")
        self.assertIn("S2 · src/api.py:9", line)
        self.assertIn("›", line)

    def test_a_title_and_a_file_are_one_line(self):
        self.store.add(
            [_finding(title="bad\x1b[2J\ntitle", file="a\nb\x1b]0;x\x07.py")]
        )
        self.open()
        text = self.text()
        self.assertNotIn("\x1b", text)
        # The escape's introducer goes; what followed it is drawn as
        # the text it is, on the title's one row.
        self.assertIn("title", self.row_with(self.grid(), "❯ bad"))
        press(self.sc, "enter")
        self.assertNotIn("\x1b", self.text())
        self.assertNotIn("\x07", self.text())

    def test_no_findings_opens_on_the_review(self):
        self.open()
        self.row_with(self.grid(), "nothing found")
        self.assertEqual([n for n, _r in self.sc.dialog.tabs()], ["Review"])
        self.assertEqual(
            self.labels(), ["Review each turn", "Reviewer", "Review now"]
        )


class SecurityAFindingsPage(_Security):
    def test_an_open_findings_page(self):
        self.seed()
        self.open()
        press(self.sc, "enter")
        text = self.text()
        self.assertIn("Security review › high one", text)
        self.assertIn("S2 · high", text)
        for fact in ("Severity", "State", "open", "File", "src/api.py:9"):
            self.assertIn(fact, text)
        self.assertIn("the id is formatted into the query", text)
        self.assertEqual(self.labels(), ["Open the file", "Dismiss…", "Back"])
        self.assertIn("Esc to go back", text)
        press(self.sc, "escape")
        self.row_with(self.grid(), "❯ high one")

    def test_dismiss_is_its_typed_line_and_closes(self):
        self.seed()
        self.open()
        press(self.sc, "enter")
        self.to("Dismiss…")
        press(self.sc, "enter")
        self.assertEqual(self.sent, ["/security dismiss S2"])
        self.assertFalse(self.sc.dialog.is_open)

    def test_open_the_file_is_its_typed_line(self):
        self.seed()
        self.open()
        press(self.sc, "enter", "enter")
        self.assertEqual(len(self.sent), 1)
        self.assertTrue(self.sent[0].startswith("/open "))
        self.assertTrue(self.sent[0].endswith("src/api.py"))
        self.assertTrue(self.sc.dialog.is_open)

    def test_a_closed_findings_page_reopens(self):
        self.seed()
        self.open()
        self.to("closed one")
        press(self.sc, "enter")
        self.assertIn("a fixture", self.text())
        self.assertEqual(self.labels(), ["Open the file", "Reopen", "Back"])
        self.to("Reopen")
        press(self.sc, "enter")
        self.assertEqual(self.sent, ["/security reopen S4"])
        self.assertFalse(self.sc.dialog.is_open)


class SecurityTheReviewTab(_Security):
    def test_the_switch_the_reviewer_and_review_now(self):
        self.open()
        press(self.sc, "space")
        self.assertEqual(self.sent, ["/security on"])
        self.to("Review now")
        press(self.sc, "enter")
        self.assertEqual(self.sent[-1], "/security review")
        self.assertFalse(self.sc.dialog.is_open)

    def test_outside_a_repository_the_switch_says_what_is_not_seen(self):
        self.open()
        self.assertIn("only the file tools' writes are seen", self.text())


class SecurityWithNoDialog(_Printed, _Security):
    def test_no_screen_prints_the_findings(self):
        st = {"security_review": False, "security_model": ""}
        run("security", self.app(screen=None, settings=st))
        self.assertIn(
            "no findings in this project — /security review reviews the "
            "branch now",
            self.printed(),
        )

    def test_the_phone_gets_the_panel(self):
        shown = []
        screen = NS(
            dialog=NS(open=lambda _s: self.fail("opened")),
            show_aside=lambda title, text, **_k: shown.append((title, text)),
        )
        st = {"security_review": False, "security_model": ""}
        run("security", self.app(screen=screen, settings=st, _no_dialog=True))
        self.assertEqual(shown[0][0], "security")
        self.assertIn("no findings in this project", shown[0][1])


class SecurityFits(_Security):
    COLS, ROWS = 80, 24

    def test_eighty_columns(self):
        self.seed()
        self.store.add(
            [_finding(title="a long title " * 8, file="a/b/c/d/e/f.py")]
        )
        self.open()
        self.fits()
        press(self.sc, "enter")
        self.fits()
        press(self.sc, "escape", "tab")
        self.fits()


class SecurityFitsWide(SecurityFits):
    COLS, ROWS = 120, 34


class SecurityFitsSmall(SecurityFits):
    COLS, ROWS = 60, 14


# -- a screen that cannot hold a dialog -------------------------------------


class _NoDialogScreen:
    def __init__(self):
        self.asides: list[tuple] = []

    def show_aside(self, title, text="", **kw):
        self.asides.append((title, text, kw))
        return {}

    def invalidate(self):
        pass


class AScreenWithNoDialog(_Printed, _Security):
    def test_cron_draws_its_panel_of_three_tabs(self):
        sc = _NoDialogScreen()
        run("cron", self.app(screen=sc))
        title, _text, kw = sc.asides[0]
        self.assertEqual(title, "cron")
        self.assertEqual(
            [t[0] for t in kw["tabs"]], ["tasks", "runs", "health"]
        )

    def test_loop_prints_its_status(self):
        run(
            "loop",
            self.app(
                screen=_NoDialogScreen(),
                loop=NS(active=False),
                _goal_scope=lambda: "x",
            ),
        )
        self.assertIn("no loop is running", self.printed())

    def test_workflows_says_none_has_run(self):
        from yvsai.core import workflow_runs

        workflow_runs.forget_all()
        run("workflows", self.app(screen=_NoDialogScreen(), settings={}))
        self.assertIn("no workflow has run here", self.printed())

    def test_security_draws_its_panel(self):
        sc = _NoDialogScreen()
        st = {"security_review": False, "security_model": ""}
        run("security", self.app(screen=sc, settings=st))
        self.assertEqual(sc.asides[0][0], "security")
        self.assertIn("no findings in this project", sc.asides[0][1])
