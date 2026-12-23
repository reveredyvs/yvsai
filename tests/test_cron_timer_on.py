"""An installed timer is on, says when it fires, and catches up a miss."""

from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from tests.test_cron_export import NOW, ExportCase  # noqa: E402
from yvsai.core.cron import export as ex  # noqa: E402
from yvsai.core.cron.run import due_now  # noqa: E402
from yvsai.store import cron as store  # noqa: E402
from yvsai.tools import cron as tools  # noqa: E402

UNIT = "yvsai-cron-dep-audit.timer"
NEXT = "Sat 2026-12-12 21:00:00 CET"


class _Case(ExportCase):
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
        self.calls = []
        self.answers = {"show": (0, NEXT + "\n")}

        def systemctl(*args):
            self.calls.append(args)
            return self.answers.get(args[0], (0, ""))

        p = mock.patch.object(ex, "_systemctl", systemctl)
        p.start()
        self.addCleanup(p.stop)
        self.addCleanup(setattr, tools, "on_change", tools.on_change)
        tools.on_change = lambda *a: None

    def install(self, kind="systemd", **kw):
        self.add(**kw)
        return tools.InstallTimer().run(name="dep-audit", kind=kind)


class TheInstallTurnsItOn(_Case):
    def test_it_reloads_then_enables_and_starts_the_timer(self):
        self.install()
        self.assertIn(("daemon-reload",), self.calls)
        self.assertIn(("enable", "--now", UNIT), self.calls)
        self.assertLess(
            self.calls.index(("daemon-reload",)),
            self.calls.index(("enable", "--now", UNIT)),
        )

    def test_the_next_fire_is_asked_of_systemd(self):
        """What the service manager says, not this program's own arithmetic:
        the point is that it really is armed."""
        self.install()
        self.assertIn(
            ("show", UNIT, "-p", "NextElapseUSecRealtime", "--value"),
            self.calls,
        )

    def test_the_result_says_it_is_on_and_when_it_fires(self):
        out = self.install()
        self.assertIn("turned on", out)
        self.assertIn(NEXT, out)
        self.assertNotIn("Run `systemctl", out)


class WhenItCannotBeTurnedOn(_Case):
    def test_a_refused_enable_is_said_in_systemds_words(self):
        self.answers["enable"] = (1, "Failed to connect to bus: denied\n")
        out = self.install()
        self.assertIn("could not turn it on", out)
        self.assertIn("Failed to connect to bus", out)
        self.assertIn(f"systemctl --user enable --now {UNIT}", out)
        self.assertNotIn("turned on", out)

    def test_a_failed_reload_is_said_too(self):
        self.answers["daemon-reload"] = (1, "reload failed\n")
        out = self.install()
        self.assertIn("could not turn it on", out)
        self.assertIn("reload failed", out)

    def test_no_systemctl_says_so(self):
        self.answers = {}
        with mock.patch.object(ex, "_systemctl", lambda *a: None):
            out = self.install()
        self.assertIn("could not turn it on", out)
        self.assertIn(f"systemctl --user enable --now {UNIT}", out)

    def test_the_files_are_still_bound_so_a_removal_takes_them(self):
        self.answers["enable"] = (1, "no\n")
        self.install()
        self.assertTrue(store.bound_timer("dep-audit"))


class LaunchdIsLoaded(_Case):
    def test_the_agent_is_loaded_and_said_to_be_on(self):
        loaded = []
        with mock.patch.object(
            ex, "_launchctl", lambda *a: loaded.append(a) or (0, "")
        ):
            out = self.install(kind="launchd")
        self.assertEqual(loaded[0][0], "load")
        self.assertTrue(loaded[0][1].endswith(".plist"))
        self.assertIn("turned on", out)


class TheCardSaysWhatHappens(_Case):
    def head(self, by="user"):
        store.save("dep-audit", "0 9 * * 1-5", "check deps", by=by, now=NOW)
        return tools.InstallTimer().header(
            {"name": "dep-audit", "kind": "systemd"}
        )

    def test_it_says_the_timer_is_turned_on(self):
        """`enable` links the timer into timers.target.wants: the card that
        always asks says that it happens."""
        self.assertIn("enable --now", self.head())

    def test_a_temporary_task_says_when_it_goes_and_takes_the_timer(self):
        head = self.head(by="model")
        task = store.load("dep-audit")
        self.assertIn("expires", head)
        self.assertIn(store.local_time(task.expires_at, task.zone), head)
        self.assertIn("timer goes with it", head)

    def test_a_task_of_the_persons_does_not(self):
        self.assertNotIn("expires", self.head(by="user"))


class KeepingDoesNotVoidTheTimer(_Case):
    def test_a_kept_task_still_matches_what_the_timer_approved(self):
        """An unclaimed start whose task no longer has the digest the timer was
        approved for is refused."""
        self.install()
        approved = store.bound_timer("dep-audit")["digest"]
        store.update("dep-audit", expires_at=NOW + 3600)
        store.keep("dep-audit", NOW)
        self.assertEqual(store.digest(store.load("dep-audit")), approved)


class TheModelIsTold(unittest.TestCase):
    def test_the_description_says_it_turns_the_timer_on(self):
        d = tools.InstallTimer.description
        self.assertIn("turns it on", d)
        self.assertIn("goes with it", d)


class AMissedFireIsCaughtUp(_Case):
    """`Persistent=true` starts the executor at boot for a fire missed while
    the machine was off; whether anything runs is still the executor's, and
    these pin the policy it now relies on."""

    def one_shot(self, **kw):
        task = store.save(
            "r", "at 2025-08-27 09:00", "x", by="user", now=NOW, **kw
        )
        from yvsai.core.cron.schedule import next_fire, parse_schedule

        at = next_fire(parse_schedule(task.schedule, task.zone), NOW)
        return task, at

    def test_the_timer_is_persistent(self):
        text, _ = ex.unit_text(self.add(), "systemd")
        self.assertIn("\nPersistent=true\n", text)

    def test_a_late_start_runs_the_missed_one_shot_as_a_catch_up(self):
        task, at = self.one_shot()
        fire, catchup, _dropped = due_now(task, at + 7200, stagger=False)
        self.assertEqual(fire, at)
        self.assertTrue(catchup)

    def test_once_it_ran_a_second_start_runs_nothing(self):
        task, at = self.one_shot()
        store.record("r", {"event": "claimed", "for": at}, at + 7200)
        self.assertIsNone(due_now(task, at + 7300, stagger=False)[0])

    def test_a_task_that_wants_no_catch_up_is_not_run_late(self):
        task, at = self.one_shot(catchup=False)
        self.assertIsNone(due_now(task, at + 7200, stagger=False)[0])

    def test_a_miss_older_than_a_week_is_not_run(self):
        task, at = self.one_shot()
        self.assertIsNone(due_now(task, at + 8 * 86400, stagger=False)[0])


if __name__ == "__main__":
    unittest.main()
