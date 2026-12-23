"""The task directory: what is on disk, and the two rules about editing it."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai import paths  # noqa: E402
from yvsai.store import cron as store  # noqa: E402

NOW = 1_756_200_000.0


class CronStoreCase(unittest.TestCase):
    """Every test gets its own YVSAI_HOME and its own project scope, so nothing
    here can see another test's tasks or the real ~/.yvsai."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        old_home = os.environ.get("YVSAI_HOME")
        os.environ["YVSAI_HOME"] = self.tmp.name
        self.addCleanup(
            lambda: (
                os.environ.__setitem__("YVSAI_HOME", old_home)
                if old_home is not None
                else os.environ.pop("YVSAI_HOME", None)
            )
        )
        old_scope = paths.current_scope()
        paths.set_current_scope("test-project")
        self.addCleanup(paths.set_current_scope, old_scope)

    def add(self, name="t", brief="do the thing", by="user", now=NOW, **kw):
        return store.save(
            name, kw.pop("schedule", "0 9 * * *"), brief, by=by, now=now, **kw
        )


class ATaskIsADirectory(CronStoreCase):
    def test_you_can_cat_the_whole_thing(self):
        self.add("dep-audit", brief="check for stale deps")
        d = paths.cron_task_dir("dep-audit")
        self.assertEqual((d / "brief.md").read_text(), "check for stale deps")
        saved = json.loads((d / "task.json").read_text())
        self.assertEqual(saved["schedule"], "0 9 * * *")
        self.assertEqual(saved["name"], "dep-audit")

    def test_it_round_trips(self):
        made = self.add("t", brief="body")
        got = store.load("t")
        self.assertEqual(got, made)
        self.assertEqual(got.brief, "body")

    def test_a_missing_task_is_none_not_an_error(self):
        self.assertIsNone(store.load("nope"))

    def test_all_tasks_is_sorted_and_skips_rubbish(self):
        self.add("b")
        self.add("a")
        junk = paths.cron_dir() / "half-written"
        junk.mkdir(parents=True)
        (junk / "task.json").write_text("{oh no")
        self.assertEqual([t.name for t in store.all_tasks()], ["a", "b"])

    def test_a_name_that_could_traverse_is_refused(self):
        """The name IS the directory."""
        for bad in ("../escape", "a/b", "", "   ", "..", "."):
            with self.subTest(name=bad):
                with self.assertRaises(store.CronError):
                    self.add(bad)

    def test_a_schedule_is_validated_before_anything_is_written(self):
        with self.assertRaises(store.CronError):
            self.add("t", schedule="0 9 * *")
        self.assertIsNone(store.load("t"))
        self.assertFalse(paths.cron_task_dir("t").exists())

    def test_a_write_leaves_no_partial_file(self):
        """Atomic: temp file in the same directory, then os.replace."""
        self.add("t")
        d = paths.cron_task_dir("t")
        self.assertEqual(
            [p.name for p in sorted(d.iterdir())], ["brief.md", "task.json"]
        )


class TheTwoRulesAboutEditing(CronStoreCase):
    def test_a_new_model_task_can_fire_at_once_and_expires(self):
        """The seven days stay."""
        from yvsai.core.cron import run

        t = self.add("t", by="model", now=1000.0)
        self.assertFalse(hasattr(t, "not_before"))
        self.assertIsNone(run.ready(t, 1000.0))
        self.assertEqual(t.expires_at, 1000.0 + store.MODEL_TTL)
        self.assertEqual(t.created_by, "model")

    def test_a_new_user_task_never_expires(self):
        t = self.add("t", by="user", now=1000.0)
        self.assertIsNone(t.expires_at)

    def test_a_model_edit_can_fire_at_once(self):
        from yvsai.core.cron import run

        self.add("t", brief="v1", by="model", now=1000.0)
        t = self.add("t", brief="v2", by="model", now=5000.0)
        self.assertIsNone(run.ready(t, 5000.0))

    def test_a_file_written_with_a_delay_loads_clean_and_is_not_held(self):
        """A `task.json` from before still carries `not_before`."""
        from yvsai.core.cron import run

        self.add("t", by="model", now=1000.0)
        p = paths.cron_task_dir("t") / "task.json"
        raw = json.loads(p.read_text())
        raw["not_before"] = 99_999.0
        p.write_text(json.dumps(raw))
        t = store.load("t")
        self.assertEqual(t.coerced, ())
        self.assertIsNone(run.ready(t, 2000.0))

    def test_a_model_edit_never_extends_expiry(self):
        first = self.add("t", brief="v1", by="model", now=1000.0)
        later = self.add("t", brief="v2", by="model", now=500_000.0)
        self.assertEqual(later.expires_at, first.expires_at)

    def test_creation_time_survives_an_edit(self):
        first = self.add("t", by="model", now=1000.0)
        later = self.add("t", brief="v2", by="model", now=5000.0)
        self.assertEqual(later.created_at, first.created_at)

    def test_only_keep_clears_the_expiry(self):
        self.add("t", by="model", now=1000.0)
        t = store.keep("t", now=2000.0)
        self.assertIsNone(t.expires_at)

    def test_a_user_edit_does_not_quietly_adopt_a_model_task(self):
        """Editing is not keeping."""
        self.add("t", by="model", now=1000.0)
        t = self.add("t", brief="v2", by="user", now=2000.0)
        self.assertEqual(t.expires_at, 1000.0 + store.MODEL_TTL)

    def test_an_edit_keeps_every_field_it_did_not_mention(self):
        """The fence is the one that matters."""
        self.add(
            "t",
            brief="v1",
            sandbox="readonly",
            deliver="file",
            on_change=True,
            max_wall=60,
            prompt="minimal",
        )
        t = self.add("t", brief="v2")
        self.assertEqual(t.sandbox, "readonly")
        self.assertEqual(t.deliver, "file")
        self.assertEqual(t.prompt, "minimal")
        self.assertTrue(t.on_change)
        self.assertEqual(t.max_wall, 60)

    def test_an_edit_that_does_mention_one_changes_it(self):
        self.add("t", brief="v1", sandbox="readonly")
        self.assertEqual(
            self.add("t", brief="v2", sandbox="off").sandbox, "off"
        )

    def test_a_fresh_task_still_gets_the_defaults(self):
        t = self.add("fresh")
        self.assertEqual((t.sandbox, t.deliver), ("workspace", "all"))

    def test_the_digest_changes_with_the_brief_and_not_with_the_clock(self):
        a = self.add("t", brief="v1", now=1000.0)
        b = self.add("t", brief="v1", now=9999.0)
        c = self.add("t", brief="v2", now=9999.0)
        self.assertEqual(a.digest, b.digest)
        self.assertNotEqual(b.digest, c.digest)

    def test_the_digest_covers_the_mode_and_the_fence(self):
        a = self.add("t", brief="x", sandbox="workspace")
        b = self.add("t", brief="x", sandbox="off")
        self.assertNotEqual(a.digest, b.digest)


class ExpiryIsASweep(CronStoreCase):
    def test_a_task_past_its_expiry_is_removed_and_named(self):
        self.add("t", by="model", now=1000.0)
        gone = store.sweep_expired(now=1000.0 + store.MODEL_TTL + 1)
        self.assertEqual(gone, ["t"])
        self.assertIsNone(store.load("t"))

    def test_a_kept_task_survives_the_sweep(self):
        self.add("t", by="model", now=1000.0)
        store.keep("t", now=2000.0)
        self.assertEqual(store.sweep_expired(now=10**12), [])

    def test_a_user_task_is_never_swept(self):
        self.add("t", by="user", now=1000.0)
        self.assertEqual(store.sweep_expired(now=10**12), [])


class TheRecord(CronStoreCase):
    def test_a_non_run_is_an_event(self):
        """The single most valuable thing in the survey, and the most expensive
        thing missing from the product that dropped fires silently for weeks.
        """
        self.add("t")
        store.record("t", {"event": "skipped", "reason": "overlap"}, now=1.0)
        self.assertEqual(store.runs("t", 10)[0]["reason"], "overlap")

    def test_every_line_carries_when_it_happened(self):
        self.add("t")
        store.record("t", {"event": "fired"}, now=1234.0)
        self.assertEqual(store.runs("t", 1)[0]["at"], 1234.0)

    def test_runs_come_back_newest_first(self):
        self.add("t")
        store.record("t", {"event": "fired"}, now=1.0)
        store.record("t", {"event": "skipped"}, now=2.0)
        self.assertEqual(
            [r["event"] for r in store.runs("t", 10)], ["skipped", "fired"]
        )

    def test_a_corrupt_line_does_not_wedge_the_log(self):
        """take_inbox()'s rule."""
        self.add("t")
        (paths.cron_task_dir("t") / "runs.jsonl").write_text("{oops\n")
        store.record("t", {"event": "fired"}, now=2.0)
        got = store.runs("t", 10)
        self.assertEqual(len(got), 1)
        self.assertEqual(got[0]["event"], "fired")

    def test_last_is_rewritten_and_runs_is_appended(self):
        self.add("t")
        store.record("t", {"event": "fired"}, now=1.0)
        store.record("t", {"event": "fired"}, now=2.0)
        self.assertEqual(store.last("t")["at"], 2.0)
        self.assertEqual(len(store.runs("t", 10)), 2)

    def test_last_of_a_task_that_never_ran_is_empty_not_missing(self):
        self.add("t")
        self.assertEqual(store.last("t"), {})

    def test_removing_a_task_takes_its_record_with_it(self):
        self.add("t")
        store.record("t", {"event": "fired"}, now=1.0)
        store.remove("t")
        self.assertIsNone(store.load("t"))
        self.assertFalse(paths.cron_task_dir("t").exists())


class TheFieldsATaskCarries(CronStoreCase):
    def test_the_defaults_are_the_decided_ones(self):
        t = self.add("t")
        self.assertEqual(
            (t.mode, t.sandbox, t.prompt, t.deliver, t.catchup),
            ("yolo", "workspace", "full", "all", True),
        )
        # `all` and not `session`: a task fires when you are not at the
        # terminal, so the answer goes to the phone too.
        self.assertEqual(store.DELIVER_DEFAULT, "all")
        self.assertEqual(t.max_wall, 1800)

    def test_the_wall_cap_is_settable_and_must_be_positive(self):
        t = self.add("t", max_wall=60)
        self.assertEqual(t.max_wall, 60)
        with self.assertRaises(store.CronError):
            self.add("u", max_wall=0)

    def test_a_legacy_max_rounds_is_accepted_and_ignored(self):
        t = self.add("t", max_rounds=5)
        self.assertFalse(hasattr(t, "max_rounds"))
        self.add("u", max_rounds=0)  # no longer raises

    def test_an_unknown_field_is_refused_rather_than_dropped(self):
        """A typo in a field name is a setting that is not in force, and the
        config layer already learned that one the expensive way."""
        with self.assertRaises(store.CronError):
            self.add("t", sandbx="workspace")

    def test_every_enum_is_checked(self):
        for bad in (
            {"mode": "plan"},
            {"sandbox": "jail"},
            {"prompt": "medium"},
            {"deliver": "carrier-pigeon"},
        ):
            with self.subTest(**bad):
                with self.assertRaises(store.CronError):
                    self.add("t", **bad)

    def test_the_zone_is_resolved_once_and_stored(self):
        """A task that silently changed zone when someone travelled would be a
        wall-clock promise the machine kept redefining."""
        t = self.add("t", zone="Asia/Kolkata")
        self.assertEqual(store.load("t").zone, "Asia/Kolkata")

    def test_update_cannot_reach_the_brief_or_the_schedule(self):
        self.add("t")
        for field in ("brief", "schedule", "created_at", "created_by"):
            with self.subTest(field=field):
                with self.assertRaises(store.CronError):
                    store.update("t", **{field: "x"})

    def test_update_changes_what_it_is_for(self):
        self.add("t")
        self.assertFalse(store.update("t", enabled=False).enabled)
        self.assertEqual(store.load("t").enabled, False)


if __name__ == "__main__":
    unittest.main()


class AHandEditedFileFailsClosed(CronStoreCase):
    """The header says the directory reads with `cat`, so it gets edited."""

    def edit(self, name="t", **fields):
        p = paths.cron_task_dir(name) / "task.json"
        raw = json.loads(p.read_text())
        raw.update(fields)
        p.write_text(json.dumps(raw))
        return store.load(name)

    def test_a_false_string_is_false(self):
        self.add()
        self.assertIs(self.edit(enabled="false").enabled, False)

    def test_a_case_typo_is_still_the_value_it_meant(self):
        self.add()
        t = self.edit(mode="Manual", sandbox="Readonly")
        self.assertEqual((t.mode, t.sandbox), ("manual", "readonly"))

    def test_an_unknown_mode_or_fence_is_the_strict_one_and_said(self):
        self.add()
        t = self.edit(mode="auto", sandbox="sometimes")
        self.assertEqual((t.mode, t.sandbox), ("manual", "readonly"))
        said = " ".join(t.coerced)
        self.assertIn("mode", said)
        self.assertIn("sandbox", said)

    def test_a_numeric_string_is_a_number(self):
        self.add()
        t = self.edit(expires_at="5000", max_wall="90")
        self.assertEqual((t.expires_at, t.max_wall), (5000.0, 90))

    def test_a_clean_file_reports_nothing(self):
        self.add()
        self.assertEqual(store.load("t").coerced, ())

    def test_the_name_is_the_folders(self):
        """`cp -r nightly nightly-2` made two tasks called `nightly`: the copy
        never fired and expiring it removed the original."""
        import shutil

        self.add("nightly")
        shutil.copytree(
            paths.cron_task_dir("nightly"), paths.cron_task_dir("nightly-2")
        )
        self.assertEqual(
            sorted(t.name for t in store.all_tasks()),
            ["nightly", "nightly-2"],
        )

    def test_a_folder_that_is_not_a_task_name_is_skipped_and_named(self):
        self.add("good")
        (paths.cron_dir() / "nightly copy").mkdir()
        self.assertEqual([t.name for t in store.all_tasks()], ["good"])
        self.assertIn("nightly copy", store.unreadable())

    def test_coercion_is_not_written_back(self):
        """Reading is not editing: the file keeps what the user typed until
        they or a save change it."""
        self.add()
        self.edit(mode="Manual")
        raw = json.loads((paths.cron_task_dir("t") / "task.json").read_text())
        self.assertEqual(raw["mode"], "Manual")
        self.assertNotIn("coerced", raw)


class TheExecutorFailsClosedToo(unittest.TestCase):
    """`arm_permissions` read an unknown mode as yolo, and the fence an unknown
    one as off."""

    def setUp(self):
        from yvsai.core import sandbox
        from yvsai.tools import permissions

        a = permissions.approvals
        saved = (a.session_mode, a.session_yolo, a.unattended, a.fired_run)
        fence = sandbox.mode

        def restore():
            a.session_mode, a.session_yolo, a.unattended, a.fired_run = saved
            sandbox.mode = fence

        self.addCleanup(restore)

    def test_an_unknown_mode_is_manual(self):
        from types import SimpleNamespace as NS

        from yvsai.core.cron import run
        from yvsai.tools import permissions

        run.arm_permissions(NS(mode="auto"))
        self.assertEqual(permissions.approvals.session_mode, "manual")
        self.assertFalse(permissions.approvals.session_yolo)

    def test_an_unknown_fence_is_readonly(self):
        from yvsai.core.cron import run

        self.assertEqual(run.fence_for("sometimes"), "readonly")
        self.assertEqual(run.fence_for("off"), "off")


class ARecordOutlivesItsTask(CronStoreCase):
    """`remove()` was an rmtree of the task directory, runs.jsonl and every
    run's log included, so a delete or an expiry took the whole record with it.
    """

    def test_a_conclusion_is_kept_after_a_delete(self):
        self.add("t")
        store.record(
            "t",
            {
                "event": "concluded",
                "run": "r1",
                "result": "changed",
                "summary": "two pools over cap",
            },
            NOW,
        )
        store.remove("t")
        rows = store.history("t")
        self.assertEqual(rows[0]["event"], "deleted")
        self.assertIn("two pools over cap", json.dumps(rows))

    def test_an_expiry_says_whether_it_ever_ran(self):
        self.add("never", by="model", now=1000.0)
        store.sweep_expired(now=1000.0 + store.MODEL_TTL + 1)
        self.assertEqual(store.history("never")[0]["ran"], "it never ran")

    def test_and_when_it_last_did(self):
        self.add("ran", by="model", now=1000.0)
        store.record(
            "ran",
            {"event": "concluded", "run": "r1", "result": "ok"},
            2000.0,
        )
        store.sweep_expired(now=1000.0 + store.MODEL_TTL + 1)
        said = store.history("ran")[0]["ran"]
        self.assertIn("last ran", said)
        self.assertIn("ok", said)

    def test_the_history_is_not_a_task(self):
        self.add("t")
        store.record("t", {"event": "concluded", "run": "r1"}, NOW)
        self.assertEqual([t.name for t in store.all_tasks()], ["t"])
        self.assertEqual(store.unreadable(), [])


class TwoWritersDoNotShareATempFile(CronStoreCase):
    """The roster's trim had the same bug and the same fix."""

    def test_concurrent_writes_never_fail(self):
        import threading

        path = paths.cron_dir() / "race" / "last.json"
        errors = []

        def hammer(tag):
            for i in range(300):
                try:
                    store._write_atomic(path, f'{{"w": "{tag}", "i": {i}}}\n')
                except Exception as e:  # noqa: BLE001
                    errors.append(e)

        threads = [threading.Thread(target=hammer, args=(t,)) for t in "ab"]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(errors, [])
        json.loads(path.read_text())


class TheRunRecordIsBounded(CronStoreCase):
    """`runs.jsonl` grew for ever and was read whole on every tick, for every
    task, by every terminal."""

    def test_it_is_trimmed_past_its_cap(self):
        from unittest import mock

        self.add("t")
        with mock.patch.object(store, "_RUNS_MAX", 4000):
            for i in range(400):
                store.record("t", {"event": "skipped", "i": i}, NOW + i)
        f = paths.cron_task_dir("t") / "runs.jsonl"
        self.assertLess(f.stat().st_size, 8000)
        self.assertEqual(store.runs("t", 1)[0]["i"], 399)

    def test_the_newest_rows_come_back_from_a_long_file(self):
        self.add("t")
        f = paths.cron_task_dir("t") / "runs.jsonl"
        old = json.dumps({"event": "skipped", "pad": "x" * 500}) + "\n"
        f.write_text(old * 4000)  # ~2 MB of history
        for i in range(5):
            store.record("t", {"event": "skipped", "i": i}, NOW + i)
        self.assertEqual([r.get("i") for r in store.runs("t", 3)], [4, 3, 2])


class AnExactMomentIsSavedAsADate(CronStoreCase):
    Z = "Europe/Berlin"

    def ts(self, h, mi, d=26):
        from datetime import datetime
        from zoneinfo import ZoneInfo

        return datetime(
            2026, 11, d, h, mi, tzinfo=ZoneInfo(self.Z)
        ).timestamp()

    def test_a_time_alone_is_saved_with_its_date(self):
        t = self.add(schedule="at 14:30", now=self.ts(10, 0), zone=self.Z)
        self.assertEqual(t.schedule, "at 2026-11-26 14:30")

    def test_a_moment_already_past_is_refused_and_nothing_written(self):
        with self.assertRaises(store.CronError) as e:
            self.add(
                schedule="at 2026-11-26 14:30", now=self.ts(15, 0), zone=self.Z
            )
        self.assertIn("passed", str(e.exception))
        self.assertIsNone(store.load("t"))

    def test_editing_one_that_has_fired_is_not_refused_for_its_time(self):
        """A fired `at` task keeps its past moment."""
        self.add(
            schedule="at 2026-11-26 14:30", now=self.ts(10, 0), zone=self.Z
        )
        t = self.add(
            brief="v2",
            schedule="at 2026-11-26 14:30",
            now=self.ts(16, 0),
            zone=self.Z,
        )
        self.assertEqual(t.brief, "v2")


class ASpentOneShotGivenANewTimeIsOnAgain(CronStoreCase):
    """A one-shot is switched off once it has run."""

    def test_a_fired_moment_given_a_new_one_is_on(self):
        from yvsai.core.cron import run

        self.add(schedule="30m", now=1000.0)
        store.update("t", enabled=False)
        t = self.add(schedule="30m", now=9000.0)
        self.assertTrue(t.enabled)
        self.assertIsNone(run.ready(t, 9000.0))

    def test_a_paused_one_whose_moment_is_ahead_stays_paused(self):
        """The control: `/cron off` on a pending one-shot is a user's decision,
        and an edit does not undo it."""
        self.add(schedule="30m", now=1000.0)
        store.update("t", enabled=False)
        t = self.add(schedule="30m", brief="v2", now=1100.0)
        self.assertFalse(t.enabled)

    def test_a_fired_one_whose_brief_is_corrected_stays_done(self):
        self.add(schedule="at 2026-11-26 14:30", now=NOW_AT - 3600, zone=ZONE)
        store.update("t", enabled=False)
        t = self.add(
            schedule="at 2026-11-26 14:30",
            brief="v2",
            now=NOW_AT + 3600,
            zone=ZONE,
        )
        self.assertFalse(t.enabled)


ZONE = "Europe/Berlin"
NOW_AT = 1795699800.0
