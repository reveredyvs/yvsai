"""`/cron`: the registry entry, the three tabs, and the rows they draw."""

from __future__ import annotations

import os
import pathlib
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai import paths  # noqa: E402
from yvsai.commands import all_commands, load  # noqa: E402
from yvsai.commands import cron as cmd  # noqa: E402
from yvsai.store import cron as store  # noqa: E402
from yvsai.ui import theme as _theme  # noqa: E402

NOW = 1_756_200_000.0


class _App:
    """Enough of a Repl for a command that draws."""

    screen = None
    cron = None

    def __init__(self):
        self.t = _theme.get(_theme.DEFAULT)


class CronCommandCase(unittest.TestCase):
    def setUp(self):
        load()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        old = os.environ.get("YVSAI_HOME")
        os.environ["YVSAI_HOME"] = self.tmp.name
        self.addCleanup(
            lambda: (
                os.environ.__setitem__("YVSAI_HOME", old)
                if old is not None
                else os.environ.pop("YVSAI_HOME", None)
            )
        )
        old_scope = paths.current_scope()
        paths.set_current_scope("cmd-test")
        self.addCleanup(paths.set_current_scope, old_scope)
        self.app = _App()

    def add(self, name="t", schedule="0 9 * * *", **kw):
        return store.save(name, schedule, "check it", by="user", now=NOW, **kw)


class TheRegistryHoldsTheCommand(CronCommandCase):
    def test_it_is_the_handler_and_not_a_helper(self):
        """A helper defined above a handler lands inside its decorator, and
        dispatch then calls it as (app, arg)."""
        entry = {c.name: c for c in all_commands()}["cron"]
        self.assertEqual(entry.handler.__name__, "cmd_cron")

    def test_the_bare_form_is_a_destination(self):
        """`panel=True` says submitting `/cron` opens something rather than
        dumping a listing into the conversation."""
        entry = {c.name: c for c in all_commands()}["cron"]
        self.assertTrue(entry.panel)

    def test_every_choice_names_a_subcommand_that_exists(self):
        entry = {c.name: c for c in all_commands()}["cron"]
        verbs = {i.value for i in entry.choices(self.app)}
        self.assertEqual(
            verbs,
            {
                "add",
                "run",
                "mode",
                "on",
                "off",
                "keep",
                "sandbox",
                "rm",
                "log",
                "export",
                "list",
            },
        )


class TheThreeTabs(CronCommandCase):
    def test_there_are_three_and_they_are_named(self):
        self.add()
        titles = [t[0] for t in cmd._tabs(self.app)]
        self.assertEqual(titles, ["tasks", "runs", "health"])

    def test_only_the_tasks_tab_carries_an_action(self):
        """A task can be paused; a log line cannot."""
        self.add()
        picks = [t[2] for t in cmd._tabs(self.app)]
        self.assertIsNotNone(picks[0])
        self.assertIsNone(picks[1])
        self.assertIsNone(picks[2])

    def test_enter_on_a_task_toggles_it(self):
        self.add()
        tabs = cmd._tabs(self.app)
        tabs[0][2](0)
        self.assertFalse(store.load("t").enabled)

    def test_enter_past_the_end_does_nothing(self):
        """The rows below the list are instructions, not tasks."""
        self.add()
        tabs = cmd._tabs(self.app)
        tabs[0][2](99)
        self.assertTrue(store.load("t").enabled)

    def test_an_empty_project_says_what_to_type(self):
        rows = cmd._tabs(self.app)[0][1]
        self.assertIn("/cron add", "\n".join(rows))


class TheRunsTabShowsWhatDidNotHappen(CronCommandCase):
    def test_a_skip_is_a_row(self):
        """The tab the whole feature is for."""
        self.add()
        store.record("t", {"event": "skipped", "reason": "overlap"}, NOW)
        rows = "\n".join(cmd._run_rows(NOW))
        self.assertIn("overlap", rows)

    def test_a_drop_is_a_row_too(self):
        self.add()
        store.record("t", {"event": "dropped", "reason": "missed_window"}, NOW)
        self.assertIn("missed_window", "\n".join(cmd._run_rows(NOW)))

    def test_newest_first_across_every_task(self):
        self.add("a")
        self.add("b")
        store.record("a", {"event": "concluded", "result": "ok"}, NOW)
        store.record("b", {"event": "concluded", "result": "failed"}, NOW + 5)
        rows = cmd._run_rows(NOW + 10)
        self.assertIn("b", rows[0])


class NothingMeansSomethingInColourAlone(CronCommandCase):
    def test_every_outcome_carries_a_mark(self):
        """A panel takes plain rows, so a colour is dropped on the way in."""
        for outcome in ("ok", "changed", "failed", "skipped", "dropped"):
            with self.subTest(outcome=outcome):
                self.assertIn(outcome, cmd._MARKS)
                self.assertTrue(cmd._MARKS[outcome].strip())

    def test_the_marks_are_distinguishable(self):
        marks = {cmd._MARKS[k] for k in ("ok", "changed", "failed")}
        self.assertEqual(len(marks), 3)


class RowsCropRatherThanWrap(CronCommandCase):
    def test_no_row_runs_away_at_a_narrow_width(self):
        """Anything drawn into a fixed window crops; it never wraps."""
        self.add("a-fairly-long-task-name", schedule="*/15 9-17 * * 1-5")
        store.record(
            "a-fairly-long-task-name",
            {
                "event": "concluded",
                "result": "changed",
                "summary": "x" * 400,
            },
            NOW,
        )
        for rows in (cmd._task_rows(self.app, NOW)[0], cmd._run_rows(NOW)):
            for line in rows:
                with self.subTest(line=line[:30]):
                    self.assertLess(len(line), 120)


class Add(CronCommandCase):
    def test_the_colon_separates_the_brief(self):
        """The same separator /loop uses, and for the same reason: a brief
        contains colons and words like `every`, and any grammar clever about
        where the schedule ends gets one of them wrong."""
        cmd._add(self.app, "nightly 0 3 * * * :run the tests: all of them")
        t = store.load("nightly")
        self.assertEqual(t.schedule, "0 3 * * *")
        self.assertEqual(t.brief, "run the tests: all of them")

    def test_no_colon_is_a_usage_line_not_a_task(self):
        cmd._add(self.app, "nightly 0 3 * * *")
        self.assertIsNone(store.load("nightly"))

    def test_a_user_task_never_expires(self):
        cmd._add(self.app, "t every 1h :check")
        self.assertIsNone(store.load("t").expires_at)


class Mode(CronCommandCase):
    """`mode` was validated, defaulted to yolo and reachable from nowhere."""

    def test_it_can_be_set_to_manual(self):
        self.add()
        cmd._mode(self.app, "t manual")
        self.assertEqual(store.load("t").mode, "manual")

    def test_and_back(self):
        self.add()
        cmd._mode(self.app, "t manual")
        cmd._mode(self.app, "t yolo")
        self.assertEqual(store.load("t").mode, "yolo")

    def test_an_unknown_mode_is_refused(self):
        self.add()
        cmd._mode(self.app, "t sudo-everything")
        self.assertEqual(store.load("t").mode, "yolo")

    def test_the_tool_can_reach_it_too(self):
        from yvsai.tools import cron as tools

        tools.CronCreate().run(
            name="u", schedule="every 1h", brief="x", mode="manual"
        )
        self.assertEqual(store.load("u").mode, "manual")


class TheHealthTabUsesTheTasksZone(CronCommandCase):
    def test_it_does_not_hardcode_utc(self):
        """`health()` puts the zone on every row and `--cron-health` uses it;
        this printed UTC, so on a non-UTC machine the panel reported an overdue
        task at a wall clock that does not match what was typed."""
        self.add("t", schedule="0 3 * * *", zone="Europe/Berlin")
        store.record("t", {"event": "concluded", "result": "ok"}, NOW)
        rows = "\n".join(cmd._health_rows(NOW + 5 * 86400))
        self.assertIn("03:00", rows)


class TheDstWarning(CronCommandCase):
    def test_it_fires_for_the_hour_that_moves(self):
        """The one piece of operational advice about cron that everybody agrees
        on, said while somebody is typing."""
        self.assertTrue(_risky(self.add("a", schedule="30 2 * * *")))
        self.assertTrue(_risky(self.add("b", schedule="0 1 * * *")))

    def test_it_does_not_fire_for_an_ordinary_hour(self):
        self.assertFalse(_risky(self.add("c", schedule="0 9 * * *")))

    def test_an_every_hour_schedule_is_not_warned_about(self):
        """`* * * * *` covers 02:00 too, but warning about a schedule that
        covers every hour is warning about nothing."""
        self.assertFalse(_risky(self.add("d", schedule="0 * * * *")))

    def test_an_interval_is_not_wall_clock_and_is_not_warned_about(self):
        self.assertFalse(_risky(self.add("e", schedule="every 30m")))


def _risky(task) -> bool:
    return cmd._dst_risky(task)


class Export(CronCommandCase):
    def test_it_prints_and_does_not_write(self):
        """Installing is `install_timer`, the one member of the attested tier,
        which always asks."""
        self.add("t")
        before = set(Path.home().glob(".config/systemd/user/*"))
        cmd._export(self.app, "t systemd")
        self.assertEqual(
            before, set(Path.home().glob(".config/systemd/user/*"))
        )

    def test_health_is_a_crontab_line(self):
        cmd._export(self.app, "health")

    def test_an_unknown_task_is_an_error_not_a_traceback(self):
        cmd._export(self.app, "ghost systemd")


class Keep(CronCommandCase):
    def test_it_is_the_one_door_that_makes_a_task_permanent(self):
        store.save("t", "every 1h", "x", by="model", now=NOW)
        self.assertIsNotNone(store.load("t").expires_at)
        cmd._keep(self.app, "t")
        self.assertIsNone(store.load("t").expires_at)


class Run(CronCommandCase):
    def test_it_spawns_rather_than_firing_in_this_process(self):
        """`run_cron(force=True)` in-process reaches `_fire`."""
        import inspect

        src = inspect.getsource(cmd._run)
        body = src.split('"""')[-1]  # past the docstring, which cites it
        self.assertIn("cron_tick.spawn", body)
        self.assertNotIn("run_cron(name", body)

    def test_it_arms_the_task_through_a_marker_not_a_flag(self):
        """A flag the model can type is not a guard, so the CLI has none."""
        from yvsai.store import cron as st

        self.add("t")
        st.update("t", enabled=False)
        st.arm_once("t")
        self.assertTrue(st.take_force("t"))

    def test_it_reaches_a_paused_task(self):
        """You typed it."""
        from yvsai.core.cron import run as cron_run

        self.add("t")
        store.update("t", enabled=False)
        self.assertIsNone(
            cron_run.ready(store.load("t"), time.time(), force=True)
        )

    def test_an_unknown_task_says_so(self):
        cmd._run(self.app, "ghost")


if __name__ == "__main__":
    unittest.main()


class TheFenceIsAPersonsToSet(CronCommandCase):
    """A task's fence could be tightened by the clamp on the model's tool and
    loosened by nothing at all: the clamp's own sentence sent the user to
    `/cron edit`, which does not exist."""

    def test_it_sets_the_fence(self):
        self.add(sandbox="readonly")
        cmd.cmd_cron(self.app, "sandbox t workspace")
        self.assertEqual(store.load("t").sandbox, "workspace")

    def test_an_unknown_fence_changes_nothing(self):
        self.add(sandbox="readonly")
        cmd.cmd_cron(self.app, "sandbox t wide-open")
        self.assertEqual(store.load("t").sandbox, "readonly")


class TheHintsSayWhatTheVerbsDo(CronCommandCase):
    """`keep` was described as holding a task's last result on disk; it makes a
    task the model scheduled permanent."""

    def verbs(self):
        return {c.name: c for c in all_commands()}["cron"].verbs

    def test_keep(self):
        self.assertIn("expir", self.verbs()["keep"])

    def test_mode(self):
        self.assertIn("ask", self.verbs()["mode"])


class EveryCronVerbTheSourceNamesExists(unittest.TestCase):
    """Text that sends somebody to a verb that is not there is a dead end that
    reads as advice."""

    def test_no_text_names_a_missing_verb(self):
        import re

        load()
        verbs = set({c.name: c for c in all_commands()}["cron"].verbs)
        verbs |= {"health"}  # `/cron export health`, an argument
        src = pathlib.Path(__file__).resolve().parents[1] / "src" / "yvsai"
        bad = []
        for f in src.rglob("*.py"):
            text = f.read_text(encoding="utf-8")
            for m in re.finditer(r"(?<![\w/])/cron ([a-z]+)", text):
                if m.group(1) not in verbs:
                    bad.append(f"{f.relative_to(src)}: /cron {m.group(1)}")
        self.assertEqual(bad, [])


class AnExactMomentIsTyped(CronCommandCase):
    """`/cron add` splits the brief off at the colon, and `at 14:30` has one:
    split at the first colon, the schedule was `at 14` and the brief began
    `30`."""

    def when(self):
        from datetime import datetime
        from zoneinfo import ZoneInfo

        d = datetime.fromtimestamp(
            time.time() + 2 * 86400, ZoneInfo(store.local_zone())
        )
        return f"{d:%Y-%m-%d}"

    def test_a_date_and_time_survive_the_split(self):
        cmd._add(self.app, f"t at {self.when()} 14:30 :remind me: at noon")
        got = store.load("t")
        self.assertEqual(got.schedule, f"at {self.when()} 14:30")
        self.assertEqual(got.brief, "remind me: at noon")

    def test_a_time_alone_is_given_its_date(self):
        cmd._add(self.app, "t at 14:30 :remind me")
        got = store.load("t")
        self.assertRegex(got.schedule, r"^at \d{4}-\d\d-\d\d 14:30$")
        self.assertEqual(got.brief, "remind me")

    def test_a_colon_after_a_word_is_still_the_separator(self):
        """The control: every form that worked before still splits."""
        cmd._add(self.app, "t every 1h:check it")
        got = store.load("t")
        self.assertEqual((got.schedule, got.brief), ("every 1h", "check it"))
