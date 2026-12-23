"""The in-app clock: what it fires, what it skips, and what it says once."""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai import paths  # noqa: E402
from yvsai.core.cron import tick as cron_tick  # noqa: E402
from yvsai.core.cron.run import CATCHUP_WINDOW, LATE, due_now  # noqa: E402
from yvsai.store import cron as store  # noqa: E402

DAY = 86400.0
NOW = 1_756_200_000.0


class _FakeProc:
    def __init__(self, done=True):
        self._done = done

    def poll(self):
        return 0 if self._done else None


class TickCase(unittest.TestCase):
    def setUp(self):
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
        paths.set_current_scope("tick-test")
        self.addCleanup(paths.set_current_scope, old_scope)
        self.spawned = []
        self.said = []

    def ticker(self):
        t = cron_tick.Ticker(
            spawn=lambda name, due: (
                self.spawned.append((name, due)) or _FakeProc(done=False)
            ),
            announce=lambda kind, name, detail, log="": self.said.append(
                (kind, name, detail)
            ),
        )
        self.addCleanup(t.stop)
        return t

    def held(self):
        """A ticker holding the clock."""
        t = self.ticker()
        self.assertTrue(t._hold())
        self.addCleanup(t._release)
        return t

    def add(self, name="t", schedule="every 1h", by="user", now=NOW, **kw):
        return store.save(name, schedule, "check it", by=by, now=now, **kw)


class TheThreadExistsOnlyWhileTasksDo(TickCase):
    def test_no_tasks_means_no_thread(self):
        """This program has no render loop and an idle session must stay at
        zero CPU."""
        t = self.ticker()
        self.assertFalse(t.start())
        self.assertIsNone(t._thread)

    def test_one_task_starts_it(self):
        self.add()
        t = self.ticker()
        self.assertTrue(t.start())
        self.assertTrue(t._thread.is_alive())
        self.assertEqual(t._thread.name, "cron-tick")


class OneTickerAcrossSessions(TickCase):
    def test_the_second_holder_does_nothing(self):
        """Two terminals must not double-fire."""
        self.add(now=NOW - DAY)
        a, b = self.ticker(), self.ticker()
        self.assertTrue(a._hold())
        self.assertFalse(b._hold())
        self.assertEqual(b.tick(NOW), [])

    def test_the_lock_moves_on_when_the_holder_lets_go(self):
        self.add(now=NOW - DAY)
        a, b = self.ticker(), self.ticker()
        a._hold()
        a._release()
        self.assertTrue(b._hold())


class WhatIsDue(TickCase):
    def test_a_fire_in_the_past_is_due(self):
        t = self.add(schedule="every 1h", now=NOW - 2 * 3600)
        at, catchup, dropped = due_now(t, NOW)
        self.assertIsNotNone(at)

    def test_nothing_scheduled_yet_is_not_due(self):
        t = self.add(schedule="every 1h", now=NOW)
        self.assertEqual(due_now(t, NOW + 60)[0], None)

    def test_six_missed_days_run_once(self):
        t = self.add(schedule="0 9 * * *", now=NOW - 7 * DAY)
        store.record("t", {"event": "concluded"}, NOW - 6 * DAY)
        at, catchup, dropped = due_now(store.load("t"), NOW)
        self.assertIsNotNone(at)
        self.assertTrue(catchup)
        self.assertGreaterEqual(dropped, 4)

    def test_the_dropped_ones_are_recorded_not_swallowed(self):
        """A miss nobody records is the exact shape of the bug this whole
        feature was designed around."""
        self.add(schedule="0 9 * * *", now=NOW - 7 * DAY)
        store.record("t", {"event": "concluded"}, NOW - 6 * DAY)
        self.ticker().tick(NOW)
        events = [r.get("event") for r in store.runs("t", 10)]
        self.assertIn("dropped", events)

    def test_a_stale_one_shot_is_not_run_at_all(self):
        """Beyond a week, "the thing that should have happened last Tuesday" is
        not work, it is archaeology."""
        t = self.add(schedule="30m", now=NOW)
        at, _catchup, _dropped = due_now(t, NOW + CATCHUP_WINDOW + DAY)
        self.assertIsNone(at)

    def test_a_daily_task_dormant_for_a_month_still_runs_today(self):
        """The other half, and the reason the window is not simply "how long
        since the last run": today's nine o'clock is worth running even if the
        last thirty were not."""
        self.add(schedule="0 9 * * *", now=NOW - 40 * DAY)
        store.record("t", {"event": "concluded"}, NOW - 39 * DAY)
        at, catchup, dropped = due_now(store.load("t"), NOW)
        self.assertIsNotNone(at)
        self.assertTrue(catchup)
        self.assertGreater(dropped, 20)

    def test_catchup_false_means_a_late_fire_is_skipped(self):
        """`post the morning digest` wants this; `bump dependencies` does not."""
        self.add(schedule="0 9 * * *", now=NOW - 3 * DAY, catchup=False)
        store.record("t", {"event": "concluded"}, NOW - 2 * DAY)
        at, _c, _d = due_now(store.load("t"), NOW)
        self.assertIsNone(at)

    def test_a_late_fire_is_marked_as_a_catch_up(self):
        t = self.add(schedule="every 1h", now=NOW - 10 * 3600)
        store.record("t", {"event": "concluded"}, NOW - 9 * 3600)
        _at, catchup, _d = due_now(store.load("t"), NOW)
        self.assertTrue(catchup)

    def test_an_on_time_fire_is_not(self):
        t = self.add(schedule="every 1h", now=NOW - 3600)
        _at, catchup, _d = due_now(t, NOW + LATE / 2)
        self.assertFalse(catchup)


class TheClaimCarriesTheMissItWasSpawnedFor(TickCase):
    """The ticker writes `claimed` before spawning and that record rewrites
    last.json with `at = now`."""

    def test_the_claim_records_the_time_it_is_for(self):
        self.add(schedule="0 9 * * *", now=NOW - 3 * DAY)
        store.record("t", {"event": "concluded"}, NOW - 2 * DAY)
        self.ticker().tick(NOW)
        claim = store.last("t")
        self.assertEqual(claim["event"], "claimed")
        self.assertTrue(claim["catchup"])
        self.assertLess(claim["for"], NOW)

    def test_the_executor_reads_it_back(self):
        from yvsai.core.cron import run as cron_run

        self.add(schedule="0 9 * * *", now=NOW - 3 * DAY)
        store.record("t", {"event": "concluded"}, NOW - 2 * DAY)
        self.ticker().tick(NOW)
        claim = store.last("t")
        # What run_cron does with the claim it finds, without booting a
        # Repl: the note is emitted for the time the claim names.
        note = cron_run.catchup_note(claim["for"], NOW, "UTC")
        self.assertIn("catch-up", note)

    def test_an_on_time_claim_is_not_marked_as_one(self):
        """Past the stagger (up to 90s) and inside `LATE`, so it is a fire
        rather than a catch-up."""
        self.add(schedule="every 1h", now=NOW - 3600)
        self.ticker().tick(NOW + 120)
        self.assertFalse(store.last("t").get("catchup"))


class ClaimBeforeRunning(TickCase):
    def test_the_claim_is_written_before_the_process_starts(self):
        """The other order is a scheduler that re-evaluates the expression on
        the next tick, finds it still matching, and fires again."""
        seen = {}

        def spy(name, due):
            seen["events"] = [r.get("event") for r in store.runs(name, 5)]
            return _FakeProc()

        self.add(schedule="every 1h", now=NOW - 2 * 3600)
        t = cron_tick.Ticker(spawn=spy, announce=None)
        self.addCleanup(t.stop)
        t.tick(NOW)
        self.assertIn("claimed", seen["events"])

    def test_a_second_tick_does_not_fire_it_again(self):
        self.add(schedule="every 1h", now=NOW - 2 * 3600)
        t = self.ticker()
        t.tick(NOW)
        first = len(self.spawned)
        t.tick(NOW + 1)
        self.assertEqual(len(self.spawned), first)

    def test_a_spawn_failure_is_recorded_rather_than_lost(self):
        def boom(name, due):
            raise OSError("no processes left")

        self.add(schedule="every 1h", now=NOW - 2 * 3600)
        t = cron_tick.Ticker(spawn=boom, announce=None)
        self.addCleanup(t.stop)
        t.tick(NOW)
        self.assertIn("spawn failed", store.runs("t", 1)[0].get("reason", ""))


class ADisabledTaskIsNotSpawned(TickCase):
    def test_disabled(self):
        self.add(schedule="every 1h", now=NOW - 2 * 3600)
        store.update("t", enabled=False)
        self.ticker().tick(NOW)
        self.assertEqual(self.spawned, [])

    def test_a_task_the_model_just_made_is_spawned_when_due(self):
        """The control, since the arming delay went: two minutes after the
        model made an `every 1m`, it runs."""
        self.add(schedule="every 1m", by="model", now=NOW)
        self.ticker().tick(NOW + 120)
        self.assertEqual([n for n, _ in self.spawned], ["t"])

    def test_an_expired_task_is_swept_and_named(self):
        """A task that vanishes without a word is worse than one that never
        expired."""
        self.add(schedule="every 1h", by="model", now=NOW)
        self.ticker().tick(NOW + store.MODEL_TTL + 1)
        self.assertIsNone(store.load("t"))
        self.assertEqual(self.said[0][0], "expired")


class AnnounceExactlyOnce(TickCase):
    def _concluded(self, run="r1", result="changed"):
        store.record(
            "t",
            {
                "event": "concluded",
                "run": run,
                "result": result,
                "summary": "found two",
            },
            NOW,
        )

    def test_a_result_is_handed_over_once(self):
        self.add()
        t = self.held()
        t._seed()
        self._concluded()
        t._collect()
        t._collect()
        self.assertEqual(len(self.said), 1)

    def test_a_restart_does_not_report_last_nights_runs_as_news(self):
        """Seeded from disk at start, which is take_finished()'s rule."""
        self.add()
        self._concluded()
        t = self.held()
        t._seed()
        t._collect()
        self.assertEqual(self.said, [])

    def test_on_change_stays_quiet_when_nothing_moved(self):
        """A monitor that speaks hourly is one you mute within a day."""
        self.add(on_change=True)
        t = self.held()
        t._seed()
        self._concluded(result="ok")
        t._collect()
        self.assertEqual(self.said, [])

    def test_on_change_speaks_when_something_did(self):
        self.add(on_change=True)
        t = self.held()
        t._seed()
        self._concluded(result="changed")
        t._collect()
        self.assertEqual(len(self.said), 1)

    def test_a_task_delivered_to_the_log_only_does_not_interrupt(self):
        """The phone leg belongs to the executor."""
        self.add(deliver="file")
        t = self.held()
        t._seed()
        self._concluded()
        t._collect()
        self.assertEqual(self.said, [])

    def test_without_on_change_every_result_is_delivered(self):
        self.add(on_change=False)
        t = self.held()
        t._seed()
        self._concluded(result="ok")
        t._collect()
        self.assertEqual(len(self.said), 1)


if __name__ == "__main__":
    unittest.main()


class OneBadTaskDoesNotStopTheRest(TickCase):
    """A raise inside `tick()` was swallowed by the loop, so one task with a
    hand-typed string where a number goes stopped every task in the project,
    silently, for as long as the file stayed that way."""

    def test_the_good_task_still_fires(self):
        import json as _json

        store.save("aaa", "every 1h", "a", by="user", now=NOW - 7200)
        store.save("bbb", "every 1h", "b", by="user", now=NOW - 7200)
        p = paths.cron_task_dir("aaa") / "task.json"
        raw = _json.loads(p.read_text())
        raw["expires_at"] = "soon"
        p.write_text(_json.dumps(raw))
        self.ticker().tick(NOW)
        self.assertIn("bbb", [n for n, _ in self.spawned])

    def test_an_unreadable_folder_is_announced_once(self):
        store.save("good", "every 1h", "a", by="user", now=NOW - 7200)
        (paths.cron_dir() / "nightly copy").mkdir()
        t = self.ticker()
        t.tick(NOW)
        t.tick(NOW + 60)
        said = [s for s in self.said if "nightly copy" in s[1] + s[2]]
        self.assertEqual(len(said), 1, self.said)


class _Died:
    def __init__(self, code=-9):
        self.code = code

    def poll(self):
        return self.code


class ARunThatDiesIsNoticed(TickCase):
    """`_collect` threw a finished process away without reading its exit code,
    and `health()` counted only `fired` as stalled."""

    def claim_and_die(self, code=-9, fired=False):
        store.save("t", "every 1h", "a", by="user", now=NOW - 7200)
        store.record("t", {"event": "claimed", "for": NOW}, NOW)
        if fired:
            store.record(
                "t", {"event": "fired", "run": "r9", "log": "/x.log"}, NOW
            )
        t = self.held()
        t._seed()
        t.adopt("t", _Died(code))
        t._collect()
        return t

    def test_a_death_before_fired_is_recorded_as_a_failure(self):
        self.claim_and_die()
        top = store.runs("t", 1)[0]
        self.assertEqual(
            (top.get("event"), top.get("result")), ("concluded", "failed")
        )
        self.assertIn("-9", top.get("error", ""))

    def test_and_said(self):
        self.claim_and_die()
        self.assertEqual([s[0] for s in self.said], ["failed"])

    def test_a_death_after_fired_keeps_its_run_and_log(self):
        self.claim_and_die(fired=True)
        top = store.runs("t", 1)[0]
        self.assertEqual(top.get("event"), "concluded")
        self.assertEqual(top.get("run"), "r9")
        self.assertEqual(top.get("log"), "/x.log")

    def test_a_run_that_recorded_its_end_is_left_alone(self):
        """The control: exit 1 after `concluded` is an ordinary failure the run
        reported itself, and must not be recorded twice."""
        store.save("t", "every 1h", "a", by="user", now=NOW - 7200)
        store.record("t", {"event": "claimed", "for": NOW}, NOW)
        store.record(
            "t",
            {"event": "concluded", "run": "r1", "result": "failed"},
            NOW,
        )
        t = self.held()
        t._seed()
        t.adopt("t", _Died(1))
        t._collect()
        self.assertEqual(
            [r["event"] for r in store.runs("t", 5)],
            ["concluded", "claimed"],
        )

    def test_health_counts_a_claim_nobody_finished(self):
        from yvsai.core.cron import run

        store.save("t", "every 1h", "a", by="user", now=NOW - 7200)
        store.record("t", {"event": "claimed", "for": NOW}, NOW)
        later = NOW + 2 * 1800 + 3600
        self.assertEqual([h["state"] for h in run.health(later)], ["stalled"])


class TheResultReachesTheSessionThatAskedForIt(TickCase):
    """Session #718: two hourly tasks fired on time and the conversation that
    made them heard nothing."""

    ME, OTHER = "me-uuid", "other-uuid"

    def setUp(self):
        super().setUp()
        old = paths.current_session()
        paths.set_current_session(self.ME)
        self.addCleanup(paths.set_current_session, old)

    def finish(self, name="t", run="r1", **kw):
        store.save(name, "every 1h", "a", by="user", now=NOW - 7200, **kw)
        t = self.ticker()
        t._seed()
        store.record(
            name,
            {"event": "concluded", "run": run, "result": "changed"},
            NOW,
        )
        return t

    def holder(self, t):
        self.assertTrue(t._hold())
        self.addCleanup(t._release)
        return t

    def test_telegram_is_the_phone_as_well_not_instead(self):
        t = self.finish(deliver="telegram", session=self.ME)
        t._collect()
        self.assertEqual([s[1] for s in self.said], ["t"])

    def test_file_tells_nobody(self):
        t = self.finish(deliver="file", session=self.ME)
        t._collect()
        self.assertEqual(self.said, [])

    def test_the_saving_session_is_told_without_the_clock(self):
        t = self.finish(session=self.ME)
        t._collect()
        self.assertEqual(len(self.said), 1)

    def test_another_open_session_is_left_to_tell_its_own(self):
        from yvsai.core import roster

        here = os.getcwd()
        roster.claim(cwd=here, uuid=self.OTHER, pid=os.getppid())
        self.addCleanup(roster.resign)
        t = self.holder(self.finish(session=self.OTHER))
        t._collect()
        self.assertEqual(self.said, [])

    def test_the_holder_speaks_for_a_session_that_is_gone(self):
        t = self.holder(self.finish(session="closed-long-ago"))
        t._collect()
        self.assertEqual(len(self.said), 1)

    def test_taking_the_clock_over_does_not_repeat_what_was_said(self):
        t = self.finish(session="closed-long-ago")
        t._collect()
        self.holder(t)
        t._collect()
        self.assertEqual(self.said, [])

    def test_a_skip_that_needs_attention_is_said_once(self):
        store.save(
            "t", "every 1h", "a", by="user", now=NOW - 7200, session=self.ME
        )
        t = self.ticker()
        t._seed()
        store.record(
            "t",
            {"event": "skipped", "reason": "no_model", "alert": True},
            NOW,
        )
        t._collect()
        t._collect()
        self.assertEqual([s[0] for s in self.said], ["skipped"])

    def test_a_drop_is_said(self):
        store.save(
            "t", "every 1h", "a", by="user", now=NOW - 7200, session=self.ME
        )
        t = self.ticker()
        t._seed()
        store.record(
            "t",
            {"event": "dropped", "reason": "missed_window", "count": 3},
            NOW,
        )
        t._collect()
        self.assertEqual([s[0] for s in self.said], ["dropped"])
        self.assertIn("3", self.said[0][2])


class TheSessionIsStampedOnSave(TickCase):
    def test_a_save_records_who_saved_it(self):
        store.save("t", "every 1h", "a", by="user", now=NOW, session="u1")
        self.assertEqual(store.load("t").session, "u1")

    def test_an_edit_without_one_keeps_it(self):
        store.save("t", "every 1h", "a", by="user", now=NOW, session="u1")
        store.save("t", "every 2h", "a", by="user", now=NOW)
        self.assertEqual(store.load("t").session, "u1")


class AnExpirySaysWhatItWas(TickCase):
    def test_it_says_it_never_ran_and_is_traced(self):
        from unittest import mock

        store.save(
            "w", "12m", "watch", by="model", now=NOW - store.MODEL_TTL - 60
        )
        with mock.patch("yvsai.core.trace.event") as ev:
            self.held().tick(NOW)
        said = [s for s in self.said if s[0] == "expired"]
        self.assertEqual(len(said), 1)
        self.assertIn("never ran", said[0][2])
        self.assertIn("cron_expired", [c.args[0] for c in ev.call_args_list])


class EveryTerminalReAsksTheClock(unittest.TestCase):
    """The clock started at boot if the project had a task, and again only when
    THIS terminal made one."""

    def test_a_turn_end_starts_it(self):
        from types import SimpleNamespace as NS

        from yvsai.app import Repl

        started = []
        app = NS(
            settings={"sound_after": 10},
            _last_activity=0.0,
            _hook=lambda *a, **k: None,
            cron=NS(start=lambda: started.append(1) or True),
        )
        Repl._hook_turn_end(app)
        self.assertEqual(started, [1])


class AStaleTimerIsSaidInWords(TickCase):
    def test_the_line_names_the_fix(self):
        store.save("t", "every 1h", "a", by="user", now=NOW - 7200)
        t = self.held()
        t._seed()
        store.record(
            "t",
            {"event": "skipped", "reason": "timer_stale", "alert": True},
            NOW,
        )
        t._collect()
        self.assertEqual(len(self.said), 1)
        self.assertIn("install_timer", self.said[0][2])


class AReasonThisProgramWroteIsASentence(unittest.TestCase):
    """The skip and drop notices put their reason inside the envelope that says
    "content from outside your machine", over a sentence that gave no cause."""

    def test_a_known_skip_reason_is_said(self):
        from yvsai.core.cron.tick import _what_to_say

        kind, detail, data = _what_to_say(
            {"event": "skipped", "reason": "no_model", "alert": True}
        )
        self.assertIn("model", detail)
        self.assertEqual(data, "")

    def test_a_known_drop_reason_is_said(self):
        from yvsai.core.cron.tick import _what_to_say

        kind, detail, data = _what_to_say(
            {"event": "dropped", "reason": "missed_window", "count": 3}
        )
        self.assertIn("catch", detail)
        self.assertEqual(data, "")

    def test_free_text_still_rides_the_envelope(self):
        from yvsai.core.cron.tick import _what_to_say

        kind, detail, data = _what_to_say(
            {
                "event": "skipped",
                "reason": "spawn failed: [Errno 2] no such file",
                "alert": True,
            }
        )
        self.assertIn("Errno", data)


class AHandRunIsToldWhereItWasTyped(TheResultReachesTheSessionThatAskedForIt):
    def concluded(self, asked_by, saved_by):
        store.save(
            "t", "every 1h", "a", by="user", now=NOW - 7200, session=saved_by
        )
        t = self.ticker()
        t._seed()
        store.record(
            "t",
            {
                "event": "concluded",
                "run": "r9",
                "result": "ok",
                "asked_by": asked_by,
            },
            NOW,
        )
        return t

    def test_the_terminal_that_typed_it_is_told(self):
        t = self.concluded(asked_by=self.ME, saved_by=self.OTHER)
        t._collect()
        self.assertEqual(len(self.said), 1)

    def test_the_terminal_that_saved_it_is_not(self):
        from yvsai.core import roster

        roster.claim(cwd=os.getcwd(), uuid=self.OTHER, pid=os.getppid())
        self.addCleanup(roster.resign)
        t = self.concluded(asked_by=self.OTHER, saved_by=self.ME)
        t._collect()
        self.assertEqual(self.said, [])

    def test_the_holder_speaks_for_an_asker_that_has_gone(self):
        t = self.holder(self.concluded(asked_by="gone", saved_by=self.OTHER))
        t._collect()
        self.assertEqual(len(self.said), 1)


class AnExactMomentFiresOnItsMinute(TickCase):
    """No stagger: a daily task with this name waits up to ninety seconds past
    its minute; an `at` task runs at the first tick in it."""

    def test_it_is_spawned_at_the_first_tick_of_its_minute(self):
        from datetime import datetime
        from zoneinfo import ZoneInfo

        z = "Europe/Berlin"
        when = (int(NOW) // 60 + 10) * 60
        said = datetime.fromtimestamp(when, ZoneInfo(z))
        self.add("nightly", schedule=f"at {said:%Y-%m-%d %H:%M}", zone=z)
        self.ticker().tick(when + 1)
        self.assertEqual([n for n, _ in self.spawned], ["nightly"])
