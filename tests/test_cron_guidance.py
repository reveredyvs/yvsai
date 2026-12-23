"""What the model is told about whether a scheduled task will really run."""

from __future__ import annotations

import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai import paths  # noqa: E402
from yvsai.store import cron as store  # noqa: E402
from yvsai.tools import cron as tools  # noqa: E402


class _Case(unittest.TestCase):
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
        paths.set_current_scope("guidance")
        self.addCleanup(paths.set_current_scope, old_scope)
        for hook in ("on_change", "keep_hook", "stop_hook"):
            self.addCleanup(setattr, tools, hook, getattr(tools, hook))
            setattr(tools, hook, None)

    def create(self, **kw):
        args = {"name": "t", "schedule": "0 9 * * *", "brief": "say hi"}
        args.update(kw)
        return tools.CronCreate().run(**args)

    def timer(self, name="t"):
        store.bind_timer(name, "systemd", ["/x/yvsai-cron-t.timer"])

    def paired(self, yes=True):
        cfg = {"token": "x", "owner_chat_id": 1} if yes else {}
        p = mock.patch("yvsai.store.telegram.load", lambda: cfg)
        p.start()
        self.addCleanup(p.stop)

    def listed(self):
        return tools.CronList().run()


class TheCreateResultSaysWhatWillFireIt(_Case):
    def test_with_no_timer_it_says_only_while_yvsai_is_open(self):
        out = self.create()
        self.assertIn("No OS timer", out)
        self.assertIn("open in this project", out)
        self.assertIn("install_timer", out)

    def test_an_edit_says_the_timer_no_longer_starts_it(self):
        """An unclaimed start whose task no longer has the approved digest is
        refused, so an edit silently stopped the OS timer; the model heard of
        it only from the notice after the missed fire."""
        self.create(brief="first")
        self.timer()
        out = self.create(brief="second")
        self.assertIn("approved for an earlier version", out)
        self.assertIn("will not start this one", out)

    def test_a_keep_card_yes_still_says_whether_a_timer_fires_it(self):
        from datetime import datetime, timedelta
        from zoneinfo import ZoneInfo

        tools.keep_hook = lambda *a, **k: "once"
        d = datetime.now(ZoneInfo(store.local_zone())) + timedelta(days=17)
        out = self.create(schedule=f"at {d:%Y-%m-%d} 21:00")
        self.assertIn("the user kept it", out)
        self.assertIn("No OS timer", out)


class AStopSaysNothingMore(_Case):
    def test_esc_on_the_keep_card_adds_no_timer_line(self):
        from datetime import datetime, timedelta
        from zoneinfo import ZoneInfo

        from yvsai.tools import permissions

        tools.keep_hook = lambda *a, **k: permissions.UNANSWERED
        tools.stop_hook = lambda: True
        d = datetime.now(ZoneInfo(store.local_zone())) + timedelta(days=17)
        out = self.create(schedule=f"at {d:%Y-%m-%d} 21:00")
        self.assertIn("nothing was saved", out)
        self.assertNotIn("OS timer", out)


class TheListingSaysWhetherEachTaskLasts(_Case):
    def test_a_temporary_task_says_when_it_expires(self):
        self.create()
        t = store.load("t")
        out = self.listed()
        self.assertIn("expires", out)
        self.assertIn(store.local_time(t.expires_at, t.zone), out)

    def test_one_whose_time_is_after_its_expiry_says_it_will_not_run(self):
        from datetime import datetime, timedelta
        from zoneinfo import ZoneInfo

        d = datetime.now(ZoneInfo(store.local_zone())) + timedelta(days=17)
        self.create(schedule=f"at {d:%Y-%m-%d} 21:00")
        self.assertIn("will not run unless", self.listed())

    def test_a_kept_task_says_it_is_the_users(self):
        self.create()
        store.keep("t", time.time())
        out = self.listed()
        self.assertNotIn("expires", out)
        self.assertIn("kept by the user", out)

    def test_a_task_with_no_timer_says_so(self):
        self.create()
        self.assertIn("No OS timer", self.listed())

    def test_a_timer_and_a_paired_phone_say_where_the_answer_goes(self):
        self.create()
        self.timer()
        self.paired()
        out = self.listed()
        self.assertIn("systemd timer fires it with yvsai closed", out)
        self.assertIn("phone", out)

    def test_a_timer_and_no_phone_say_the_next_terminal_tells_it(self):
        """Since the queue of runs nobody was told about, the next terminal
        opened, in any project, tells it."""
        self.create()
        self.timer()
        self.paired(False)
        out = self.listed()
        self.assertIn("next terminal", out)
        self.assertIn("Telegram is not paired", out)
        self.assertNotIn("only in its run log", out)

    def test_a_paired_phone_and_the_next_terminal_both(self):
        self.create()
        self.timer()
        self.paired()
        out = self.listed()
        self.assertIn("phone", out)
        self.assertIn("next terminal", out)

    def test_a_task_that_tells_nobody_says_so(self):
        self.create()
        store.update("t", deliver="file")
        self.timer()
        out = self.listed()
        self.assertIn("only in its run log", out)
        self.assertNotIn("next terminal", out)

    def test_a_paused_task_is_not_said_to_fire(self):
        self.create()
        store.update("t", enabled=False)
        self.assertNotIn("No OS timer", self.listed())

    def test_a_stale_timer_is_named(self):
        self.create(brief="first")
        self.timer()
        self.create(brief="second")
        self.assertIn("approved for an earlier version", self.listed())


class TheDescriptionsPointAtIt(unittest.TestCase):
    def test_harness_says_where_to_ask_whether_a_task_will_run(self):
        """The cron tools are parked, so in a later session the one line that
        reaches every request is the way to the answer."""
        from yvsai.core.params import HARNESS

        line = next(
            ln for ln in HARNESS.split(". ") if "cron_create runs" in ln
        )
        rest = HARNESS[HARNESS.index(line) :][:300]
        self.assertIn("cron_list", rest)

    def test_cron_list_says_it_reports_whether_a_task_lasts(self):
        d = tools.CronList.description
        self.assertIn("expires", d)
        self.assertIn("OS timer", d)


if __name__ == "__main__":
    unittest.main()
