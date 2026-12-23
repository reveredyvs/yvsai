"""The files a dream pass keeps: its marks, its inbox, its record, its lock."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from tests import sandbox_home
from yvsai import paths
from yvsai.core.dream import state


class _Home(unittest.TestCase):
    def setUp(self):
        self.home = Path(tempfile.mkdtemp(prefix="yvsai-dstate-"))
        self.addCleanup(shutil.rmtree, self.home, ignore_errors=True)
        sandbox_home(self, self.home)
        self.scope = "home-x-proj"


class TheStateIsNew(_Home):
    def test_the_old_marks_are_not_read(self):
        f = paths.dream_file(self.scope)
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(json.dumps({"sessions": {"4": 90}, "last_run": 5.0}))
        s = state.load(self.scope)
        self.assertEqual(s.get("read", {}), {})
        self.assertNotIn("4", s.get("read", {}))

    def test_it_round_trips(self):
        s = state.load(self.scope)
        s["read"] = {"7": 12}
        s["last_error"] = "x" * 900
        state.save(self.scope, s)
        back = state.load(self.scope)
        self.assertEqual(back["read"], {"7": 12})
        # Kept whole: 200 characters cut the HTTP 400's reason off.
        self.assertEqual(len(back["last_error"]), 900)

    def test_unreadable_is_empty(self):
        f = paths.dream_file(self.scope)
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text("{not json")
        self.assertEqual(state.load(self.scope), {})

    def test_the_dream_dir_is_under_the_projects_memory(self):
        self.assertEqual(
            state.dream_dir(self.scope),
            paths.project_memory_dir(self.scope) / "dream",
        )


class ItIsDueOnlyOnceCaughtUp(unittest.TestCase):
    NOW = 1_800_000_000.0

    def test_never_caught_up_is_never_due(self):
        self.assertFalse(state.due({}, self.NOW))

    def test_caught_up_and_never_run_is_due(self):
        self.assertTrue(state.due({"caught_up": 1.0}, self.NOW))

    def test_a_day_after_the_last_run(self):
        s = {"caught_up": 1.0, "last_run": self.NOW - state.DUE_AFTER + 5}
        self.assertFalse(state.due(s, self.NOW))
        s["last_run"] = self.NOW - state.DUE_AFTER
        self.assertTrue(state.due(s, self.NOW))

    def test_a_retry_stamp_holds_it_off(self):
        s = {"caught_up": 1.0, "retry_after": self.NOW + 60}
        self.assertFalse(state.due(s, self.NOW))

    def test_a_last_run_in_the_future_is_a_clock_moved(self):
        s = {"caught_up": 1.0, "last_run": self.NOW + 3600}
        self.assertFalse(state.due(s, self.NOW))


class TheInboxKeepsOrder(_Home):
    def test_written_files_come_back_oldest_first(self):
        a = state.write_inbox(self.scope, 9, 0, 4, {"cands": [1]})
        time.sleep(0.01)
        b = state.write_inbox(self.scope, 3, 0, 2, {"cands": [2]})
        got = state.inbox(self.scope)
        self.assertEqual([p for p, _ in got], [a, b])
        self.assertEqual(got[0][1]["cands"], [1])
        self.assertEqual(a.name, "9-0-4.json")

    def test_rewrite_keeps_its_place(self):
        a = state.write_inbox(self.scope, 1, 0, 2, {"cands": [1, 2]})
        state.rewrite_inbox(a, {"cands": [2]})
        self.assertEqual(state.inbox(self.scope)[0][1]["cands"], [2])

    def test_done_leaves_the_inbox(self):
        a = state.write_inbox(self.scope, 1, 0, 2, {"cands": [1]})
        state.to_done(a, {"cands": [1], "decisions": ["wrote x"]})
        self.assertEqual(state.inbox(self.scope), [])
        done = list((state.dream_dir(self.scope) / "done").iterdir())
        self.assertEqual(len(done), 1)
        self.assertEqual(
            json.loads(done[0].read_text())["decisions"], ["wrote x"]
        )


class DoneFilesAge(_Home):
    def test_a_month_old_record_goes(self):
        a = state.write_inbox(self.scope, 1, 0, 2, {})
        state.to_done(a, {})
        b = state.write_inbox(self.scope, 2, 0, 2, {})
        state.to_done(b, {})
        done = sorted((state.dream_dir(self.scope) / "done").iterdir())
        old = time.time() - (state.DONE_DAYS + 1) * 86400
        os.utime(done[0], (old, old))
        state.prune_done(self.scope, time.time())
        left = list((state.dream_dir(self.scope) / "done").iterdir())
        self.assertEqual(left, [done[1]])


class TheLockIsOnePerProject(_Home):
    def test_a_second_take_fails_while_the_holder_lives(self):
        self.assertTrue(state.take_lock(self.scope, "alpha-vega"))
        self.addCleanup(state.release_lock, self.scope)
        # The holder is this process, alive: nobody else may take it.
        self.assertFalse(state.take_lock(self.scope, "bravo-rigel"))
        held = state.lock_holder(self.scope)
        self.assertEqual(held["name"], "alpha-vega")
        self.assertEqual(held["pid"], os.getpid())

    def test_release_frees_it(self):
        state.take_lock(self.scope, "a")
        state.release_lock(self.scope)
        self.assertIsNone(state.lock_holder(self.scope))
        self.assertTrue(state.take_lock(self.scope, "b"))
        state.release_lock(self.scope)

    def test_a_dead_holder_is_taken_over(self):
        dead = subprocess.Popen([sys.executable, "-c", "pass"])
        dead.wait()
        lock = state.dream_dir(self.scope) / "lock"
        lock.parent.mkdir(parents=True, exist_ok=True)
        lock.write_text(json.dumps({"pid": dead.pid, "name": "gone"}))
        self.assertIsNone(state.lock_holder(self.scope))
        self.assertTrue(state.take_lock(self.scope, "me"))
        state.release_lock(self.scope)

    def test_the_step_is_read_by_others(self):
        state.take_lock(self.scope, "alpha-vega")
        self.addCleanup(state.release_lock, self.scope)
        state.set_step(self.scope, "reading 3/12")
        self.assertEqual(state.lock_holder(self.scope)["step"], "reading 3/12")

    def test_release_leaves_another_holders_lock(self):
        lock = state.dream_dir(self.scope) / "lock"
        lock.parent.mkdir(parents=True, exist_ok=True)
        lock.write_text(json.dumps({"pid": os.getppid(), "name": "parent"}))
        state.release_lock(self.scope)
        self.assertTrue(lock.exists())


class ARetryComesBack(unittest.TestCase):
    def test_it_is_due_again_once_the_retry_has_passed(self):
        now = 2_000_000_000.0
        s = {"caught_up": True, "retry_after": now - 1}
        self.assertTrue(state.due(s, now))


if __name__ == "__main__":
    unittest.main()


class TheFolderIsTheGuardedMemory(unittest.TestCase):
    """A candidate in `inbox/` becomes a page with nobody having said it, and a
    lock written by hand stops every pass in the project."""

    def setUp(self):
        self._had = hasattr(paths._local, "scope")
        self._was = getattr(paths._local, "scope", "")
        paths._local.scope = "github.com/probe/dream-folder"

    def tearDown(self):
        if self._had:
            paths._local.scope = self._was
        else:
            del paths._local.scope

    def targets(self):
        d = paths.dream_dir(paths.current_scope())
        return {
            "an inbox file": d / "inbox" / "604-0-46.json",
            "the lock": d / "lock",
            "a done record": d / "done" / "604-0-46.json",
        }

    def test_a_write_there_is_refused_by_every_door(self):
        from yvsai.tools.permissions import (
            approvals,
            tool_hardline,
            writing_here_is_hardline,
        )

        for label, p in self.targets().items():
            with self.subTest(label=label):
                self.assertIsNotNone(writing_here_is_hardline(str(p)))
                self.assertIsNotNone(
                    tool_hardline("write_file", {"path": str(p)})
                )
                v = approvals.check(f"echo x > {p}")
                self.assertFalse(v.allowed)
                self.assertFalse(v.needs_prompt)
