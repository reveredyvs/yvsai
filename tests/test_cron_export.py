"""Handing the clock to the OS: the unit text, and the tool that installs it."""

from __future__ import annotations

import os
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai import paths  # noqa: E402
from yvsai.core.cron import schedule as sched  # noqa: E402
from yvsai.core.cron import export as ex  # noqa: E402
from yvsai.store import cron as store  # noqa: E402
from yvsai.tools import cron as tools  # noqa: E402

NOW = 1_756_200_000.0


class ExportCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        for var, value in (
            ("YVSAI_HOME", self.tmp.name),
            ("YVSAI_SCOPE", "github.com/example/repo"),
        ):
            old = os.environ.get(var)
            os.environ[var] = value
            self.addCleanup(
                lambda v=var, o=old: (
                    os.environ.__setitem__(v, o)
                    if o is not None
                    else os.environ.pop(v, None)
                )
            )

        from unittest import mock

        for fn in ("_systemctl", "_launchctl"):
            p = mock.patch.object(ex, fn, lambda *a: (0, ""))
            p.start()
            self.addCleanup(p.stop)

    def add(self, name="dep-audit", schedule="0 9 * * 1-5", **kw):
        return store.save(
            name, schedule, "check deps", by="user", now=NOW, **kw
        )


class TheUnitCarriesWhatItNeedsToFindTheTask(ExportCase):
    def test_the_scope_is_in_it(self):
        """An exported timer runs in whatever directory systemd started it in."""
        text, _where = ex.unit_text(self.add(), "systemd")
        self.assertIn("YVSAI_SCOPE=github.com/example/repo", text)

    def test_the_command_is_the_executor_and_nothing_else(self):
        text, _ = ex.unit_text(self.add(), "systemd")
        self.assertIn("--cron dep-audit", text)
        self.assertNotIn("--force", text)

    def test_it_uses_the_interpreter_rather_than_a_name_on_path(self):
        """A timer started by systemd gets a minimal PATH, and an entry point
        installed in a venv is not on it."""
        text, _ = ex.unit_text(self.add(), "systemd")
        # As the door names it: the interpreter's folder resolved, so a
        # venv reached through a link is named where it really is.
        exe = paths.self_argv()[0]
        self.assertTrue(os.path.isabs(exe), exe)
        self.assertIn(exe, text)

    def test_the_home_is_carried_only_when_it_is_set(self):
        """Baking in the default pins the unit to a path that is right today
        and wrong the moment somebody moves their state."""
        task = self.add()
        text, _ = ex.unit_text(task, "systemd")
        self.assertIn("YVSAI_HOME", text)  # set by this test's setUp
        saved = os.environ["YVSAI_HOME"]
        os.environ["YVSAI_HOME"] = ""
        try:
            self.assertNotIn("YVSAI_HOME", ex._env())
        finally:
            os.environ["YVSAI_HOME"] = saved

    def test_a_missed_fire_is_handed_to_the_executor(self):
        """`Persistent=` was left unset so the executor alone would decide a
        missed fire."""
        text, _ = ex.unit_text(self.add(), "systemd")
        self.assertIn("\nPersistent=true\n", text)

    def test_it_writes_both_halves(self):
        """A timer without its service is a unit that fails at 3am with a
        message nobody reads."""
        text, where = ex.unit_text(self.add(), "systemd")
        self.assertIn(".service", text)
        self.assertIn("[Timer]", text)
        self.assertTrue(str(where).endswith(".timer"))


class TheCalendarTranslation(ExportCase):
    CASES = [
        ("0 9 * * 1-5", "Mon,Tue,Wed,Thu,Fri *-*-* 09:00:00"),
        ("*/15 * * * *", "*-*-* *:00,15,30,45:00"),
        ("0 0 1 * *", "*-*-01 00:00:00"),
        ("30 2 * * 0", "Sun *-*-* 02:30:00"),
        ("0 9 * * *", "*-*-* 09:00:00"),
        # `*/2` in day-of-month. The first version translated the text
        # and emitted `0/2`, which systemd rejects outright because
        # day-of-month starts at 1.
        (
            "0 9 */2 * *",
            "*-*-01,03,05,07,09,11,13,15,17,19,21,23,25,27,29,31 09:00:00",
        ),
    ]

    def test_every_case(self):
        """Weekdays at nine is the schedule people actually write; an export
        that refuses it is an export nobody can use."""
        for expr, want in self.CASES:
            with self.subTest(expr=expr):
                s = sched.parse_schedule(expr, "UTC")
                self.assertEqual(ex._oncalendar(s), want)

    @unittest.skipUnless(
        shutil.which("systemd-analyze"), "systemd-analyze not available"
    )
    def test_systemd_itself_accepts_every_one(self):
        """The only test here that cannot be fooled by agreeing with the code
        that produced it."""
        for expr, _want in self.CASES + [("0 9 * * *", "")]:
            with self.subTest(expr=expr):
                cal = ex._oncalendar(sched.parse_schedule(expr, "UTC"))
                out = subprocess.run(
                    ["systemd-analyze", "calendar", cal],
                    capture_output=True,
                    text=True,
                )
                self.assertEqual(out.returncode, 0, out.stderr)

    def test_day_of_month_and_weekday_together_are_refused(self):
        """Cron matches if EITHER field does; systemd's calendar ANDs them."""
        s = sched.parse_schedule("0 9 1 * 1", "UTC")
        self.assertEqual(ex._oncalendar(s), "")
        with self.assertRaises(sched.CronError):
            ex.unit_text(self.add("both", schedule="0 9 1 * 1"), "systemd")

    def test_an_interval_becomes_a_minute_step(self):
        s = sched.parse_schedule("every 30m", "UTC")
        self.assertEqual(ex._oncalendar(s), "*:0/30")

    def test_an_expression_that_does_not_translate_is_refused(self):
        """Rather than guessed at."""
        with self.assertRaises(sched.CronError):
            ex.unit_text(self.add("odd", schedule="every 7m"), "systemd")

    def test_the_refusal_names_its_own_reason(self):
        """One sentence answered every schedule a calendar cannot say, "an
        interval has to divide an hour or a day", and the model read it of `1m`
        and told the user systemd cannot say a minute."""
        with self.assertRaises(sched.CronError) as step:
            ex.unit_text(self.add("step", schedule="every 7m"), "systemd")
        self.assertIn("divide an hour", str(step.exception))
        with self.assertRaises(sched.CronError) as both:
            ex.unit_text(self.add("both", schedule="0 9 1 * 1"), "systemd")
        self.assertIn("day of the week", str(both.exception))
        self.assertNotIn("interval", str(both.exception))


class Crontab(ExportCase):
    def test_it_is_the_expression_as_written(self):
        line, _ = ex.unit_text(self.add(), "crontab")
        self.assertTrue(line.startswith("0 9 * * 1-5 "))
        self.assertIn("--cron dep-audit", line)

    def test_it_refuses_a_schedule_cron_cannot_say(self):
        with self.assertRaises(sched.CronError):
            ex.unit_text(self.add("odd", schedule="every 45m"), "crontab")

    def test_the_health_line_is_a_crontab_entry(self):
        """The watchdog only works because it is outside the thing it watches."""
        line = ex.health_line()
        self.assertIn("--cron-health", line)
        self.assertTrue(line.startswith("*/10 * * * * "))


class Launchd(ExportCase):
    def test_it_is_a_plist_that_names_the_task(self):
        text, where = ex.unit_text(self.add(), "launchd")
        self.assertIn("<plist", text)
        self.assertIn("dep-audit", text)
        self.assertTrue(str(where).endswith(".plist"))

    def test_it_does_not_run_at_load(self):
        """Loading a timer is not asking for it to fire now."""
        text, _ = ex.unit_text(self.add(), "launchd")
        self.assertIn("<key>RunAtLoad</key><false/>", text)

    def test_a_cron_schedule_becomes_a_calendar_and_not_an_interval(self):
        """The first version substituted `StartInterval 3600` for anything it
        could not express, so a weekday-morning task exported to launchd ran
        hourly, seven days a week."""
        text, _ = ex.unit_text(self.add(schedule="0 9 * * 1-5"), "launchd")
        self.assertIn("StartCalendarInterval", text)
        self.assertNotIn("StartInterval", text)
        self.assertEqual(text.count("<dict><key>Hour</key>"), 5)

    def test_an_interval_still_uses_start_interval(self):
        text, _ = ex.unit_text(self.add("iv", schedule="every 30m"), "launchd")
        self.assertIn("<key>StartInterval</key><integer>1800</integer>", text)

    def test_a_one_shot_is_refused(self):
        with self.assertRaises(sched.CronError):
            ex.unit_text(self.add("once", schedule="30m"), "launchd")

    def test_the_or_case_becomes_two_entries(self):
        """The one place launchd beats systemd: an array of dicts IS an OR, so
        day-of-month and day-of-week both constrained means what cron means."""
        text, _ = ex.unit_text(
            self.add("both", schedule="0 9 1 * 1"), "launchd"
        )
        self.assertIn("<key>Day</key><integer>1</integer>", text)
        self.assertIn("<key>Weekday</key><integer>1</integer>", text)

    def test_a_schedule_with_too_many_triggers_is_refused(self):
        """288 fires a day is a wall of XML nobody reads, and every line of it
        is a run."""
        with self.assertRaises(sched.CronError):
            ex.unit_text(
                self.add("busy", schedule="*/5 9-17 * * *"), "launchd"
            )


class TheInstallTool(ExportCase):
    def setUp(self):
        super().setUp()
        # Redirect HOME so nothing here can write into the real
        # ~/.config/systemd/user
        old = os.environ.get("HOME")
        os.environ["HOME"] = self.tmp.name
        self.addCleanup(
            lambda: (
                os.environ.__setitem__("HOME", old)
                if old is not None
                else os.environ.pop("HOME", None)
            )
        )
        self.said = []
        self.addCleanup(setattr, tools, "on_change", tools.on_change)
        tools.on_change = lambda *a: self.said.append(a)

    def test_it_writes_the_timer_and_the_service(self):
        self.add()
        out = tools.InstallTimer().run(name="dep-audit", kind="systemd")
        base = Path(self.tmp.name) / ".config/systemd/user"
        self.assertTrue((base / "yvsai-cron-dep-audit.timer").exists())
        self.assertTrue((base / "yvsai-cron-dep-audit.service").exists())
        self.assertIn("wrote", out)

    def test_it_says_it_is_on(self):
        """A unit written and never enabled is a scheduled task that silently
        does not exist."""
        self.add()
        out = tools.InstallTimer().run(name="dep-audit")
        self.assertIn("turned on", out)

    def test_crontab_is_printed_rather_than_installed(self):
        """Editing somebody's crontab from a tool is a write to a place this
        program has no business owning."""
        self.add()
        out = tools.InstallTimer().run(name="dep-audit", kind="crontab")
        self.assertIn("crontab -e", out)

    def test_an_unknown_task_is_an_error_not_a_traceback(self):
        self.assertTrue(
            tools.InstallTimer().run(name="ghost").startswith("error")
        )

    def test_a_name_that_could_traverse_is_an_error(self):
        self.assertTrue(
            tools.InstallTimer().run(name="../x").startswith("error")
        )

    def test_the_install_is_announced(self):
        self.add()
        tools.InstallTimer().run(name="dep-audit")
        self.assertEqual(self.said[-1][0], "install")

    def test_the_prompt_names_every_file_it_writes(self):
        self.add()
        head = tools.InstallTimer().header(
            {"name": "dep-audit", "kind": "systemd"}
        )
        self.assertIn("yvsai-cron-dep-audit.timer", head)
        self.assertIn("yvsai-cron-dep-audit.service", head)
        self.assertIn("systemd/user", head)

    def test_the_prompt_says_when_it_fires_and_what_it_runs(self):
        """The two facts that decide what actually happens."""
        self.add()
        head = tools.InstallTimer().header({"name": "dep-audit"})
        self.assertIn("OnCalendar=", head)
        self.assertIn("--cron dep-audit", head)

    def test_the_files_named_are_the_files_written(self):
        self.add()
        text, where = ex.unit_text(store.load("dep-audit"), "systemd")
        named = tools._targets(text, where)
        written = tools._write_units(text, where)
        self.assertEqual(sorted(named), sorted(written))


if __name__ == "__main__":
    unittest.main()


def _unit(text: str, ext: str) -> str:
    """One of the two files in a systemd export."""
    for chunk in text.split("# --- "):
        head, _, body = chunk.partition("\n")
        if head.strip().endswith(ext):
            return body
    return ""


def _line(text: str, key: str) -> str:
    return next(
        (ln for ln in text.splitlines() if ln.startswith(key + "=")), ""
    )


class TheCardIsPutOnlyForAUnitThatCanBeWritten(ExportCase):
    """A unit that cannot be written is refused before anybody is asked
    (`unready`), in the tool's own words, with no route: nobody approved it,
    because nobody was asked."""

    def setUp(self):
        super().setUp()
        # HOME away from the real ~/.config/systemd/user, as
        # `TheInstallTool` does: the control really installs.
        old = os.environ.get("HOME")
        os.environ["HOME"] = self.tmp.name
        self.addCleanup(
            lambda: (
                os.environ.__setitem__("HOME", old)
                if old is not None
                else os.environ.pop("HOME", None)
            )
        )

    def turn(self, schedule):
        from unittest import mock

        from tests.test_permit_probe_tools import _Turn
        from yvsai.core.session import Session

        self.add("t", schedule=schedule)
        asked = []

        def prompt(inner, command, description, *a, **k):
            asked.append(command)
            return "once"

        self.enterContext(
            mock.patch.object(Session, "approval_prompt", prompt)
        )
        driver = _Turn()
        driver.addCleanup = self.addCleanup
        tools_ = driver.run_turn(
            [("install_timer", {"name": "t"})], extra=[tools.InstallTimer()]
        )
        return asked, tools_[0].content

    def test_an_unwritable_unit_puts_no_card(self):
        asked, got = self.turn("0 9 1 * 1")
        self.assertEqual(asked, [])
        self.assertIn("day of the week", got)
        self.assertNotIn("route=", got)

    def test_a_writable_one_still_asks(self):
        # The control: the tier still asks, under yolo, and says so.
        asked, got = self.turn("0 9 * * 1-5")
        self.assertEqual(len(asked), 1)
        self.assertIn("yvsai-cron-t.timer", asked[0])
        self.assertIn('route="the user approved this call"', got)


class AFailureIsForgottenWhenItsTaskChanges(
    TheCardIsPutOnlyForAUnitThatCanBeWritten
):
    test_an_unwritable_unit_puts_no_card = None
    test_a_writable_one_still_asks = None

    def round_of(self, *calls):
        from unittest import mock

        from tests.test_permit_probe_tools import _Turn
        from yvsai.core.session import Session

        self.add("t", schedule="0 9 1 * 1")
        asked = []

        def prompt(inner, command, description, *a, **k):
            asked.append(command)
            return "once"

        self.enterContext(
            mock.patch.object(Session, "approval_prompt", prompt)
        )
        driver = _Turn()
        driver.addCleanup = self.addCleanup
        got = driver.run_turn(
            list(calls), extra=[tools.InstallTimer(), _Fix()]
        )
        return asked, [m.content for m in got]

    def test_the_same_call_after_the_task_was_fixed_runs(self):
        install = ("install_timer", {"name": "t", "kind": "systemd"})
        asked, (first, _, third) = self.round_of(
            install, ("fix_t", {}), install
        )
        self.assertIn("day of the week", first)
        self.assertEqual(len(asked), 1)
        self.assertNotIn("this exact call", third)
        self.assertIn('route="the user approved this call"', third)

    def test_with_nothing_changed_it_is_still_a_repeat(self):
        # The control: the guard is still there for a loop.
        install = ("install_timer", {"name": "t", "kind": "systemd"})
        asked, (first, second) = self.round_of(install, install)
        self.assertEqual(asked, [])
        self.assertIn("this exact call", second)

    def test_the_note_says_the_call_did_not_run(self):
        install = ("install_timer", {"name": "t", "kind": "systemd"})
        _, (_, second) = self.round_of(install, install)
        self.assertIn("not run", second)
        self.assertNotIn("about to be", second)

    def test_a_refused_call_leaves_a_trace_row(self):
        """The trace of that session showed the edit and the dodge, and not the
        refusals between them: a call refused without running wrote no row."""
        from unittest import mock

        from yvsai.core import trace

        rows = []
        real = trace.event
        self.enterContext(
            mock.patch.object(
                trace,
                "event",
                lambda _k, **f: (rows.append((_k, f)), real(_k, **f)),
            )
        )
        install = ("install_timer", {"name": "t", "kind": "systemd"})
        self.round_of(install, install)
        refused = [f["kind"] for k, f in rows if k == "tool_refused"]
        self.assertEqual(refused, ["gate", "repeat"])


class _Fix(tools.Tool):
    """Stands in for `cron_create` editing the task: the guard asks the task,
    not who changed it."""

    name = "fix_t"
    description = "fix the task"
    parameters = {"type": "object", "properties": {}}

    def run(self, **kw):
        store.save("t", "0 9 * * 1-5", "check deps", by="user", now=NOW)
        return "fixed"


class TheUnitIsRightWhereItWasWrong(ExportCase):
    def systemd(self, task):
        text, _ = ex.unit_text(task, "systemd")
        return _unit(text, ".timer"), _unit(text, ".service")

    def test_a_day_long_interval_is_a_daily_time(self):
        timer, _ = self.systemd(self.add("d", schedule="every 24h"))
        line = _line(timer, "OnCalendar")
        self.assertRegex(line, r"OnCalendar=\*-\*-\* \d\d:\d\d:00 ")
        # The calendar, not the zone after it
        cal = line.split("=", 1)[1].rsplit(" ", 1)[0]
        self.assertNotIn("/", cal)

    def test_an_interval_that_does_not_divide_the_day_is_refused(self):
        for every in ("every 23h", "every 5h", "every 7m"):
            with self.subTest(every=every):
                with self.assertRaises(sched.CronError):
                    ex.unit_text(self.add("x", schedule=every), "systemd")

    def test_an_interval_under_a_minute_is_refused_at_save(self):
        """The clock looks once a minute, so `every 45s` could only ever be
        every minute, every fire after the first a catch-up."""
        with self.assertRaises(sched.CronError):
            self.add("s", schedule="every 45s")

    def test_an_interval_keeps_its_own_minute(self):
        """`every 15m` created at :07 fires at :07, :22, :37, :52 in the app;
        the unit says the same rather than the hour's quarters."""
        import time as _t

        anchor = _t.mktime((2026, 11, 25, 9, 7, 0, 0, 0, -1))
        t = store.save(
            "q",
            "every 15m",
            "x",
            by="user",
            now=anchor,
            zone=store.local_zone(),
        )
        timer, _ = self.systemd(t)
        self.assertIn("*:07/15:00", _line(timer, "OnCalendar"))

    def test_the_zone_is_on_the_calendar(self):
        timer, _ = self.systemd(self.add("z", zone="Asia/Tokyo"))
        self.assertTrue(_line(timer, "OnCalendar").endswith(" Asia/Tokyo"))

    def test_an_environment_value_with_a_space_is_quoted(self):
        os.environ["YVSAI_SCOPE"] = "/home/someone/My Project"
        _, service = self.systemd(self.add())
        self.assertIn(
            'Environment="YVSAI_SCOPE=/home/someone/My Project"', service
        )

    def test_it_runs_in_the_project(self):
        _, service = self.systemd(self.add())
        self.assertEqual(
            _line(service, "WorkingDirectory"),
            "WorkingDirectory=" + os.getcwd(),
        )

    def test_launchd_runs_in_the_project_too(self):
        text, _ = ex.unit_text(self.add("l", schedule="0 9 * * *"), "launchd")
        self.assertIn("<key>WorkingDirectory</key>", text)

    @unittest.skipUnless(
        shutil.which("systemd-analyze"), "systemd-analyze not available"
    )
    def test_systemd_accepts_the_unit_in_a_path_with_a_space(self):
        """`verify` reads the files as systemd will, which is the check the
        earlier calendar test could not make about the service."""
        os.environ["YVSAI_SCOPE"] = "/home/someone/My Project"
        text, _ = ex.unit_text(self.add("v", schedule="every 24h"), "systemd")
        d = Path(self.tmp.name) / "unit dir"
        d.mkdir()
        files = []
        for ext in (".service", ".timer"):
            f = d / f"yvsai-cron-v{ext}"
            f.write_text(_unit(text, ext))
            files.append(str(f))
        out = subprocess.run(
            ["systemd-analyze", "--user", "verify", *files],
            capture_output=True,
            text=True,
        )
        self.assertNotIn("Invalid environment", out.stderr)
        self.assertNotIn("Failed to parse", out.stderr)
        cal = _line(_unit(text, ".timer"), "OnCalendar").split("=", 1)[1]
        ok = subprocess.run(
            ["systemd-analyze", "calendar", cal], capture_output=True
        )
        self.assertEqual(ok.returncode, 0)


class AUnitCannotBeTalkedIntoSayingMore(ExportCase):
    """A unit file is line-based and systemd expands `%` and `$` in it."""

    def test_a_newline_in_the_directory_is_refused(self):
        d = Path(self.tmp.name) / "x\nExecStartPre=false"
        d.mkdir()
        old = os.getcwd()
        os.chdir(d)
        self.addCleanup(os.chdir, old)
        for kind in ("systemd", "launchd"):
            with self.subTest(kind=kind):
                with self.assertRaises(sched.CronError):
                    ex.unit_text(self.add(schedule="0 9 * * *"), kind)

    def test_a_newline_in_the_scope_is_refused(self):
        os.environ["YVSAI_SCOPE"] = "x\nExecStartPre=/bin/false"
        for kind in ("systemd", "launchd", "crontab"):
            with self.subTest(kind=kind):
                with self.assertRaises(sched.CronError):
                    ex.unit_text(self.add(schedule="0 9 * * *"), kind)

    def test_a_trailing_backslash_in_the_directory_is_refused(self):
        d = Path(self.tmp.name) / "ends\\"
        d.mkdir()
        old = os.getcwd()
        os.chdir(d)
        self.addCleanup(os.chdir, old)
        with self.assertRaises(sched.CronError):
            ex.unit_text(self.add(schedule="0 9 * * *"), "systemd")

    def test_execstart_escapes_what_systemd_expands(self):
        from unittest import mock

        # `$` is expanded in the ARGUMENTS and not in the program's own
        # path
        argv = ["/opt/a %n $HOME/py", "-m", "yvsai $X"]
        with mock.patch.object(ex.paths, "self_argv", lambda: argv):
            text, _ = ex.unit_text(self.add(schedule="0 9 * * *"), "systemd")
        start = _line(_unit(text, ".service"), "ExecStart")
        self.assertIn('ExecStart="/opt/a %%n $HOME/py" ', start)
        self.assertIn('"yvsai $$X"', start)

    def test_a_crontab_line_escapes_percent(self):
        os.environ["YVSAI_SCOPE"] = "/home/x/100%"
        line, _ = ex.unit_text(self.add(schedule="0 9 * * *"), "crontab")
        self.assertIn("100\\%", line)
        self.assertNotIn("100%", line.replace("100\\%", ""))


class TheWatchdogLineIsHeldToTheSameRule(ExportCase):
    """`/cron export health` prints a second crontab line, built the old way: a
    `%` in the scope cut the command at it, and a newline added a line of
    somebody else's to the crontab it is pasted into."""

    def test_percent_is_escaped(self):
        os.environ["YVSAI_SCOPE"] = "/home/x/100%"
        line = ex.health_line()
        self.assertIn("100\\%", line)
        self.assertNotIn("100%", line.replace("100\\%", ""))

    def test_a_newline_is_refused(self):
        os.environ["YVSAI_SCOPE"] = "x\n* * * * * false"
        with self.assertRaises(sched.CronError):
            ex.health_line()

    def test_the_command_says_why_instead_of_crashing(self):
        from types import SimpleNamespace as NS
        from unittest import mock

        from yvsai.commands import cron as cron_cmd
        from yvsai.ui import theme

        os.environ["YVSAI_SCOPE"] = "x\n* * * * * false"
        errors = []
        app = NS(t=theme.get("fool"))
        with (
            mock.patch.object(
                cron_cmd.render, "error", lambda msg, t: errors.append(msg)
            ),
            mock.patch.object(cron_cmd.C, "show_panel"),
        ):
            cron_cmd._export(app, "health")
        self.assertEqual(len(errors), 1)
        self.assertIn("control character", errors[0])


class ATimerIsBoundToWhatWasApproved(ExportCase):
    """The approval for `install_timer` names a task as it stood; the unit runs
    `--cron <name>`, which reads the task as it stands at 03:00."""

    def setUp(self):
        super().setUp()
        old = os.environ.get("HOME")
        os.environ["HOME"] = self.tmp.name
        self.addCleanup(
            lambda: (
                os.environ.__setitem__("HOME", old)
                if old is not None
                else os.environ.pop("HOME", None)
            )
        )
        from unittest import mock

        self.calls = []
        p = mock.patch.object(
            ex, "_systemctl", lambda *a: self.calls.append(a)
        )
        p.start()
        self.addCleanup(p.stop)
        self.addCleanup(setattr, tools, "on_change", tools.on_change)
        tools.on_change = lambda *a: None
        self.base = Path(self.tmp.name) / ".config/systemd/user"

    def install(self):
        self.add()
        out = tools.InstallTimer().run(name="dep-audit", kind="systemd")
        self.assertIn("wrote", out)

    def test_the_install_records_what_it_approved(self):
        self.install()
        task = store.load("dep-audit")
        self.assertEqual(
            store.bound_timer("dep-audit").get("digest"), store.digest(task)
        )

    def test_removing_the_task_takes_its_units_down(self):
        self.install()
        store.remove("dep-audit")
        self.assertFalse((self.base / "yvsai-cron-dep-audit.timer").exists())
        self.assertFalse((self.base / "yvsai-cron-dep-audit.service").exists())
        self.assertIn(
            ("disable", "--now", "yvsai-cron-dep-audit.timer"), self.calls
        )

    def test_an_expiry_takes_them_down_too(self):
        store.save(
            "m", "0 9 * * *", "x", by="model", now=NOW, sandbox="readonly"
        )
        tools.InstallTimer().run(name="m", kind="systemd")
        self.assertTrue((self.base / "yvsai-cron-m.timer").exists())
        store.sweep_expired(now=NOW + store.MODEL_TTL + 1)
        self.assertFalse((self.base / "yvsai-cron-m.timer").exists())

    def test_only_its_own_files_are_removed(self):
        """The record names paths; a path outside the unit directory, or not
        one of this task's names, is left alone whatever it says."""
        self.install()
        other = Path(self.tmp.name) / "keep-me.txt"
        other.write_text("x")
        info = store.bound_timer("dep-audit")
        info["files"].append(str(other))
        store._write_atomic(store.timer_file("dep-audit"), json.dumps(info))
        store.remove("dep-audit")
        self.assertTrue(other.exists())


class TheInstallPromptSaysWhatItWillRun(ExportCase):
    def header(self, kind="systemd", by="user", **kw):
        store.save(
            "dep-audit", "0 9 * * 1-5", "check deps", by=by, now=NOW, **kw
        )
        return tools.InstallTimer().header({"name": "dep-audit", "kind": kind})

    def test_it_names_mode_fence_and_author(self):
        h = self.header(mode="yolo", sandbox="off", by="model")
        self.assertIn("yolo", h)
        self.assertIn("off", h)
        self.assertIn("model", h)

    def test_it_quotes_the_start_of_the_brief(self):
        h = self.header()
        self.assertIn("check deps", h)

    def test_a_launchd_calendar_says_when(self):
        h = self.header(kind="launchd")
        self.assertIn("0 9 * * 1-5", h)


class TheFileMarkerIsOnlyAMarkerAtTheStartOfALine(
    ATimerIsBoundToWhatWasApproved
):
    """The systemd export is two files in one string, separated by `# ---
    <path>` lines, and the writer split on that text ANYWHERE."""

    def test_a_marker_inside_a_value_writes_nowhere_else(self):
        out = Path(self.tmp.name) / "elsewhere"
        d = Path(f"{self.tmp.name}/a # --- {out}")
        d.mkdir(parents=True)
        old = os.getcwd()
        os.chdir(d)
        self.addCleanup(os.chdir, old)
        self.add()
        tools.InstallTimer().run(name="dep-audit", kind="systemd")
        self.assertFalse(out.exists())
        service = self.base / "yvsai-cron-dep-audit.service"
        self.assertIn("ExecStart=", service.read_text())

    def test_a_target_outside_the_unit_directory_is_refused(self):
        text = f"# --- {self.tmp.name}/elsewhere\nx\n"
        with self.assertRaises(OSError):
            tools._write_units(text, self.base / "yvsai-cron-dep-audit.timer")
        self.assertFalse((Path(self.tmp.name) / "elsewhere").exists())

    def test_the_card_names_every_file_in_full(self):
        self.add()
        h = tools.InstallTimer().header({"name": "dep-audit"})
        self.assertIn(str(self.base / "yvsai-cron-dep-audit.service"), h)
        self.assertIn(str(self.base / "yvsai-cron-dep-audit.timer"), h)

    def test_a_zone_that_is_not_a_zone_is_refused(self):
        """The zone reaches `OnCalendar=` as written, so it is pinned that
        `parse_schedule` refuses one that is not a zone for EVERY kind."""
        from dataclasses import replace
        from unittest import mock

        stand_down = mock.patch.object(ex, "_check_calendar", lambda cal: None)
        stand_down.start()
        self.addCleanup(stand_down.stop)
        for schedule in ("0 9 * * 1-5", "every 1h"):
            self.add(schedule=schedule)
            task = store.load("dep-audit")
            for zone in ("UTC\nExecStartPre=false", "Not/AZone"):
                with self.subTest(schedule=schedule, zone=zone):
                    with self.assertRaises(sched.CronError):
                        ex.unit_text(replace(task, zone=zone), "systemd")


class ADelayIsAMoment(ExportCase):
    """`30m` is a one-shot, and `cron_create`'s own description offers it as
    one."""

    def test_a_delay_is_the_moment_it_comes_due(self):
        from datetime import datetime
        from zoneinfo import ZoneInfo

        task = self.add("soon", schedule="30m", zone="Europe/Berlin")
        text, _ = ex.unit_text(task, "systemd")
        due = datetime.fromtimestamp(
            task.created_at + 1800, ZoneInfo("Europe/Berlin")
        )
        self.assertEqual(
            _line(_unit(text, ".timer"), "OnCalendar"),
            f"OnCalendar={due:%Y-%m-%d %H:%M:%S} Europe/Berlin",
        )

    def test_the_clock_and_the_unit_agree(self):
        from datetime import datetime
        from zoneinfo import ZoneInfo

        task = self.add("minute", schedule="1m", zone="UTC")
        s = sched.parse_schedule(task.schedule, task.zone)
        fire = sched.next_fire(s, task.created_at, task.created_at)
        text, _ = ex.unit_text(task, "systemd")
        due = datetime.fromtimestamp(fire, ZoneInfo("UTC"))
        self.assertIn(
            f"{due:%Y-%m-%d %H:%M:%S} UTC",
            _line(_unit(text, ".timer"), "OnCalendar"),
        )

    def test_launchd_still_refuses_a_one_shot(self):
        # The control: launchd has no year, so it has no one-shot at
        # all.
        with self.assertRaises(sched.CronError):
            ex.unit_text(self.add("once", schedule="30m"), "launchd")


class APassedMomentIsNotInstalled(ExportCase):
    """A delay's moment is the task's making plus the delay, and the attested
    card waits on a user: `1m` answered a minute late is a unit whose
    OnCalendar has passed, which systemd takes with "Next elapse."""

    def setUp(self):
        super().setUp()
        old = os.environ.get("HOME")
        os.environ["HOME"] = self.tmp.name
        self.addCleanup(
            lambda: (
                os.environ.__setitem__("HOME", old)
                if old is not None
                else os.environ.pop("HOME", None)
            )
        )

    def one_shot(self, schedule="1m", made_ago=120.0):
        import time

        return store.save(
            "soon",
            schedule,
            "check deps",
            by="user",
            now=time.time() - made_ago,
        )

    def test_a_passed_delay_is_refused_before_the_card(self):
        self.one_shot()
        said = tools.InstallTimer().unready({"name": "soon"})
        self.assertIn("passed", said)
        self.assertTrue(said.startswith("error"))

    def test_and_a_passed_exact_moment(self):
        store.save(
            "soon", "at 2025-09-01 09:00", "check deps", by="user", now=NOW
        )
        self.assertIn("passed", tools.InstallTimer().unready({"name": "soon"}))

    def test_a_card_answered_late_installs_nothing(self):
        self.one_shot()
        said = tools.InstallTimer().run(name="soon", kind="systemd")
        self.assertIn("passed", said)
        unit_dir = Path(self.tmp.name) / ".config" / "systemd" / "user"
        self.assertFalse(
            any(unit_dir.glob("*")) if unit_dir.exists() else False
        )

    def test_one_still_to_come_is_asked_about(self):
        # The control: a delay whose moment is ahead is installable.
        self.one_shot(schedule="30m", made_ago=5.0)
        self.assertEqual(tools.InstallTimer().unready({"name": "soon"}), "")


class TheFenceIsDescribedWhereItIsChosen(unittest.TestCase):
    def test_cron_create_says_what_readonly_writes(self):
        """The model chose `readonly` for a review that runs tests, from
        "workspace (default), readonly, or off" and nothing else."""
        d = tools.CronCreate.parameters["properties"]["sandbox"]["description"]
        self.assertIn("$TMPDIR", d)
        self.assertIn("xvfb-run", d)


class AnExactMoment(ExportCase):
    """Only a calendar with a year can say a one-shot. systemd's can, so an
    `at` task survives the app being closed; crontab and launchd have no year,
    and a line there would fire on that day every year."""

    def systemd(self, task):
        text, _ = ex.unit_text(task, "systemd")
        return _unit(text, ".timer"), _unit(text, ".service")

    def task(self):
        return self.add(
            "m", schedule="at 2025-09-01 09:00", zone="Europe/Berlin"
        )

    def test_systemd_names_the_whole_date_in_the_zone(self):
        timer, _ = self.systemd(self.task())
        self.assertEqual(
            _line(timer, "OnCalendar"),
            "OnCalendar=2025-09-01 09:00:00 Europe/Berlin",
        )

    def test_crontab_refuses_it(self):
        with self.assertRaises(sched.CronError):
            ex.unit_text(self.task(), "crontab")

    def test_launchd_refuses_it(self):
        with self.assertRaises(sched.CronError):
            ex.unit_text(self.task(), "launchd")
