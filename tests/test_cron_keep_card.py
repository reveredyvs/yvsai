"""A task the model schedules past its seven days asks the user to keep it."""

from __future__ import annotations

import os
import sys
import tempfile
import time
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai import paths  # noqa: E402
from yvsai.store import cron as store  # noqa: E402
from yvsai.tools import cron as tools  # noqa: E402
from yvsai.tools import permissions  # noqa: E402


class _Case(unittest.TestCase):
    answer = "once"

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
        paths.set_current_scope("keep-card")
        self.addCleanup(paths.set_current_scope, old_scope)
        self.said = []
        self.addCleanup(setattr, tools, "on_change", tools.on_change)
        tools.on_change = lambda kind, name, detail: self.said.append(
            (kind, name, detail)
        )
        self.asked = []

        def hook(command, description, asker=None, tool=""):
            self.asked.append((command, description, tool))
            return self.answer

        self.addCleanup(setattr, tools, "keep_hook", tools.keep_hook)
        tools.keep_hook = hook
        self.stopped = False
        self.addCleanup(setattr, tools, "stop_hook", tools.stop_hook)
        tools.stop_hook = lambda: self.stopped

    def when(self, days, hm="09:00"):
        d = datetime.now(ZoneInfo(store.local_zone())) + timedelta(days=days)
        return f"at {d:%Y-%m-%d} {hm}"

    def create(self, **kw):
        args = {"name": "t", "schedule": "0 9 * * *", "brief": "say hi"}
        args.update(kw)
        return tools.CronCreate().run(**args)


class AskedOnlyPastTheSevenDays(_Case):
    def test_a_one_shot_further_out_asks(self):
        self.create(schedule=self.when(17))
        self.assertEqual(len(self.asked), 1)

    def test_the_card_says_when_it_would_expire_and_when_it_fires(self):
        t0 = time.time()
        self.create(schedule=self.when(17, "21:00"))
        command, description, _tool = self.asked[0]
        card = command + " " + description
        expires = store.local_time(t0 + store.MODEL_TTL, store.local_zone())
        self.assertIn(expires[:10], card)
        self.assertIn(self.when(17, "21:00")[3:], card)
        self.assertIn("7 days", card)

    def test_the_card_carries_the_whole_brief_and_what_it_may_do(self):
        """A yes makes a task the model wrote permanent, so the card shows all
        of what is being kept never a cut that hides the rest of the
        instruction."""
        long = "say hi " * 20 + "then delete the build directory"
        self.create(schedule=self.when(17), brief=long, sandbox="off")
        command, description, _tool = self.asked[0]
        card = command + " " + description
        self.assertIn("then delete the build directory", card)
        task = store.load("t")
        self.assertIn(task.mode, card)
        self.assertIn(f"fence {task.sandbox}", card)

    def test_the_dates_ride_the_line_that_wraps(self):
        """The card wraps and scrolls its command and crops its one-row
        description to the width, so the dates are in the command and the
        description is short enough for an 80-column card."""
        t0 = time.time()
        self.create(schedule=self.when(17, "21:00"))
        command, description, _tool = self.asked[0]
        expires = store.local_time(t0 + store.MODEL_TTL, store.local_zone())
        self.assertIn(expires[:10], command)
        self.assertLessEqual(len(description), 76)
        self.assertIn("yes", description.lower())

    def test_a_one_shot_inside_them_does_not(self):
        out = self.create(schedule=self.when(2))
        self.assertEqual(self.asked, [])
        self.assertIsNotNone(store.load("t").expires_at)
        self.assertNotIn("kept", out)

    def test_a_daily_task_works_as_it_did(self):
        self.create(schedule="0 9 * * *")
        self.create(name="u", schedule="every 10m")
        self.assertEqual(self.asked, [])

    def test_a_long_interval_asks_even_when_its_first_fire_is_near(self):
        soon = datetime.now(ZoneInfo(store.local_zone())) + timedelta(days=3)
        self.create(schedule=f"0 9 {soon.day} * *")
        self.assertEqual(len(self.asked), 1)

    def test_an_interval_longer_than_a_week_asks(self):
        self.create(schedule="every 200h")
        self.assertEqual(len(self.asked), 1)

    def test_a_weekly_task_across_a_clock_change_works_as_it_did(self):
        zone = "Europe/Berlin"
        now = datetime(2027, 10, 24, 12, 0, tzinfo=ZoneInfo(zone)).timestamp()
        task = store.save(
            "w", "0 9 * * 1", "x", by="model", now=now, zone=zone
        )
        self.assertFalse(tools._past_its_week(task, now))

    def test_yolo_does_not_skip_it(self):
        """The card is the user's `/cron keep`, not a permission gate, so the
        mode that waives gates does not waive it."""
        a = permissions.approvals
        self.addCleanup(setattr, a, "session_yolo", a.session_yolo)
        a.session_yolo = True
        self.create(schedule=self.when(17))
        self.assertEqual(len(self.asked), 1)

    def test_an_edit_that_moves_it_past_them_asks(self):
        self.create(schedule=self.when(2))
        self.assertEqual(self.asked, [])
        self.create(schedule=self.when(17))
        self.assertEqual(len(self.asked), 1)

    def test_a_task_the_person_already_kept_is_not_asked_about(self):
        self.answer = "once"
        self.create(schedule=self.when(17))
        self.create(schedule=self.when(18))  # refused: theirs now
        self.assertEqual(len(self.asked), 1)


class YesKeepsIt(_Case):
    def test_it_no_longer_expires(self):
        self.create(schedule=self.when(17))
        self.assertIsNone(store.load("t").expires_at)

    def test_any_yes_keeps_it_and_nothing_is_stored(self):
        """The card has five answers; any approving one is the yes."""
        for i, yes in enumerate(("session", "always")):
            self.answer = yes
            self.create(name=f"t{i}", schedule=self.when(17))
            self.assertIsNone(store.load(f"t{i}").expires_at)
        self.create(name="t9", schedule=self.when(17))
        self.assertEqual(len(self.asked), 3)

    def test_the_model_is_told_the_user_kept_it(self):
        out = self.create(schedule=self.when(17))
        self.assertIn("the user kept it", out)
        self.assertNotIn("will not run unless", out)
        self.assertNotIn("It expires", out)

    def test_the_model_is_told_it_is_theirs_now(self):
        """Kept, the model may no longer edit or delete it."""
        out = self.create(schedule=self.when(17))
        self.assertIn("/cron", out)
        self.assertIn("theirs", out)

    def test_the_keep_is_announced(self):
        self.create(schedule=self.when(17))
        self.assertIn("keep", [kind for kind, _n, _d in self.said])


class NoLeavesItOnItsSevenDays(_Case):
    answer = "deny"

    def test_it_still_expires(self):
        self.create(schedule=self.when(17))
        t = store.load("t")
        self.assertIsNotNone(t)
        self.assertIsNotNone(t.expires_at)

    def test_the_model_is_told_the_user_chose_not_to(self):
        out = self.create(schedule=self.when(17))
        self.assertIn("the user chose not to keep it", out)
        self.assertIn("will not run", out)
        self.assertIn("/cron keep", out)

    def test_nothing_is_announced_as_kept(self):
        self.create(schedule=self.when(17))
        self.assertNotIn("keep", [kind for kind, _n, _d in self.said])


class NotAnsweringIsNotNo(_Case):
    answer = permissions.UNANSWERED

    def test_unanswered_keeps_nothing_and_says_nobody_said_no(self):
        out = self.create(schedule=self.when(17))
        self.assertIsNotNone(store.load("t").expires_at)
        self.assertIn("nobody answered", out)
        self.assertNotIn("chose not", out)

    def test_a_hook_refusal_is_named_as_a_hook(self):
        self.answer = permissions.hook_denial("policy")
        out = self.create(schedule=self.when(17))
        self.assertIsNotNone(store.load("t").expires_at)
        self.assertIn("hook", out)
        self.assertIn("was not asked", out)
        self.assertNotIn("chose not", out)

    def test_no_one_to_ask_says_so(self):
        tools.keep_hook = None
        out = self.create(schedule=self.when(17))
        self.assertIsNotNone(store.load("t").expires_at)
        self.assertIn("nobody to ask", out)
        self.assertNotIn("chose not", out)


class EscOnTheCardUndoesTheSave(_Case):
    """Esc on a card stops the turn and the loop tells the model "nothing
    further in this turn ran" in place of the tool's answer."""

    answer = permissions.UNANSWERED

    def test_a_new_task_is_not_left_behind(self):
        self.stopped = True
        self.create(schedule=self.when(17))
        self.assertIsNone(store.load("t"))

    def test_the_screen_says_it_was_taken_back(self):
        self.stopped = True
        self.create(schedule=self.when(17))
        self.assertEqual(self.said[-1][0], "delete")

    def test_an_edit_is_put_back_as_it_was(self):
        self.create(schedule=self.when(2), brief="first")
        self.stopped = True
        self.create(schedule=self.when(17), brief="second")
        t = store.load("t")
        self.assertEqual(t.brief, "first")
        self.assertEqual(t.schedule, self.when(2))

    def test_a_card_that_timed_out_keeps_the_temporary_task(self):
        self.create(schedule=self.when(17))
        self.assertIsNotNone(store.load("t"))


class TheModelIsToldBeforeItAsks(unittest.TestCase):
    def test_the_description_says_a_far_task_asks_to_be_kept(self):
        d = tools.CronCreate.description
        self.assertIn("asked", d)
        self.assertIn("seven days", d)

    def test_the_description_names_the_timer_tool(self):
        self.assertIn("install_timer", tools.CronCreate.description)


class TheScreenSaysWhatHappened(unittest.TestCase):
    def said(self, kind):
        import types
        from unittest import mock

        from yvsai.core import background

        lines = []
        app = types.SimpleNamespace(t=None, cron=None)
        with mock.patch.object(
            background.render, "info", lambda msg, t=None: lines.append(msg)
        ):
            background.cron_changed(app, kind, "t", "detail")
        return lines[0]

    def test_a_keep_says_kept(self):
        self.assertTrue(self.said("keep").startswith("kept t"))

    def test_an_install_says_installed(self):
        line = self.said("install")
        self.assertNotIn("removed", line)
        self.assertIn("timer", line)

    def test_a_delete_still_says_removed(self):
        self.assertTrue(self.said("delete").startswith("removed t"))


class TheAppWiresTheCard(unittest.TestCase):
    def test_the_repl_hands_its_prompt_to_the_tool(self):
        """The hook is wired where the cron tools are registered; without it
        the card never shows and every far task reads unanswered."""
        import inspect

        from yvsai import app

        src = inspect.getsource(app)
        self.assertIn("_cron_tools.keep_hook = self.approval_prompt", src)
        self.assertIn("_cron_tools.stop_hook = self._interrupt.is_set", src)


if __name__ == "__main__":
    unittest.main()
