from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_goal_one_key import _OneKey  # noqa: E402


class _Loop(_OneKey):
    def woken(self, s):
        """A terminal: a screen, and a composer whose submits are kept."""
        got = []
        s._submit = lambda text, **kw: got.append((text, kw))
        s.screen = object()
        return got

    def loop(self, s, arg: str):
        from yvsai.commands.loop import cmd_loop

        cmd_loop(s, arg)
        self.addCleanup(self._stop, s)

    @staticmethod
    def _stop(s):
        from yvsai.core import loopdriver

        loopdriver.finish(s, "test over")


class NoWantMeansTheOpenGoal(_Loop):
    def test_it_loops_on_the_goal_already_open(self):
        s = self.session(row=7)
        self.goals.set_goal(s._goal_scope(), "create snake game 3")
        self.loop(s, "smart")
        self.assertTrue(s.loop.active)
        self.assertTrue(s.loop.smart)
        self.assertTrue(s.loop.on_goal)
        self.assertEqual(s.loop.want, "create snake game 3")

    def test_with_no_goal_open_it_says_so_and_starts_nothing(self):
        s = self.session(row=7)
        self.loop(s, "smart")
        self.assertFalse(s.loop.active)
        self.assertIn("no goal is open", self.out.getvalue())

    def test_bare_shows_the_status(self):
        s = self.session(row=7)
        self.loop(s, "")
        self.assertFalse(s.loop.active)
        self.assertIn("no loop is running", self.out.getvalue())
        self.assertNotIn("needs a want", self.out.getvalue())


class TheCommandRunsBesideATurn(_Loop):
    def test_it_is_live(self):
        from yvsai import commands

        self.assertTrue(commands.named("/loop stop").live)


class LoopYoloIsNotSaved(_Loop):
    def test_the_settings_file_keeps_the_mode_it_had(self):
        """Scoped to the loop: a quit or a crash mid-loop wrote yolo for every
        session after."""
        from yvsai.store import settings as store
        from yvsai.tools import permissions

        s = self.session(row=7)
        s.settings["permission_mode"] = "manual"
        was = permissions.approvals.session_mode
        self.addCleanup(setattr, permissions.approvals, "session_mode", was)
        permissions.approvals.session_mode = "manual"
        saved = []
        with mock.patch.object(
            store, "save_settings", lambda st: saved.append(dict(st))
        ):
            self.loop(s, "yolo :ship it")
            self.assertEqual(permissions.approvals.session_mode, "yolo")
            self.assertEqual(s.settings["permission_mode"], "manual")
            self.assertFalse(
                any(st.get("permission_mode") == "yolo" for st in saved)
            )
            self._stop(s)
        self.assertEqual(permissions.approvals.session_mode, "manual")


class ResumeEndsTheLoop(_Loop):
    def test_a_loop_does_not_follow_you_into_another_conversation(self):
        """`/new` ended it, `/resume` did not: the loop went on in the
        conversation you opened, on that conversation's goal."""
        from yvsai.commands import session as CS
        from yvsai.store.db import db

        s = self.session(row=7)
        self.loop(s, ":ship it")
        sid = db().new_session("m", {})
        db().add_message(sid, 0, "user", "hello there")
        s._replay = lambda msgs, turns=0: None
        CS.cmd_resume(s, f"#{sid}")
        self.assertEqual(s._session_id, sid)
        self.assertFalse(s.loop.active)


class GoalAnswersReachTheLoop(_Loop):
    def paused(self, s):
        self.goals.set_goal(s._goal_scope(), "ship it", by="model")
        self.loop(s, ":ship it")
        s.loop.paused = True
        s.loop.pause_resumable = False

    def test_accept_ends_the_loop(self):
        s = self.session(row=7)
        got = self.woken(s)
        self.paused(s)
        scope = s._goal_scope()
        self.goals.note_refusal(scope, True, ["x"])
        self.goals.note_refusal(scope, False, ["x"])
        self.goal(s, "accept")
        self.assertFalse(s.loop.active)
        self.assertEqual(got, [])

    def test_reopen_carries_the_loop_on_with_your_words(self):
        s = self.session(row=7)
        self.woken(s)
        self.paused(s)
        scope = s._goal_scope()
        self.goals.note_refusal(scope, True, ["x"])
        self.goals.note_refusal(scope, False, ["x"])
        self.goal(s, "reopen the fixture path is wrong")
        self.assertTrue(s.loop.active)
        self.assertFalse(s.loop.paused)
        self.assertIn("the fixture path is wrong", str(s.history[-1].content))

    def test_a_new_aim_carries_a_paused_loop_on(self):
        s = self.session(row=7)
        self.woken(s)
        self.paused(s)
        self.goal(s, "build the level editor")
        self.assertFalse(s.loop.paused)
        self.assertIn("build the level editor", str(s.history[-1].content))


if __name__ == "__main__":
    unittest.main()
