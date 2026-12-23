"""A loop that pauses for you pings the phone."""

from __future__ import annotations

import os
import tempfile
import time
import unittest

import yvsai.app as app
from yvsai.core import loopdriver
from yvsai.core.telegram import glue as tgglue


def _bind(fn):
    """Stand in for a function that takes `app` first now."""
    return lambda _app, *a, **k: fn(*a, **k)


class _Phone:
    """This terminal's attachment to the daemon, its sends recorded."""

    def __init__(self):
        self.sent: list[dict] = []

    def send(self, msg):
        self.sent.append(msg)
        return True


class LoopNotify(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        prev = os.environ.get("YVSAI_HOME")
        os.environ["YVSAI_HOME"] = self.tmp.name
        self.addCleanup(
            lambda: (
                os.environ.__setitem__("YVSAI_HOME", prev)
                if prev is not None
                else os.environ.pop("YVSAI_HOME", None)
            )
        )

    def _repl(self):
        r = app.Repl()
        self.phone = _Phone()
        r._tg = self.phone
        return r

    def test_a_pause_pings_the_phone_with_the_goal(self):
        r = self._repl()
        r._last_activity = time.time()  # at the keyboard
        tgglue.notify_escalation(r, "finish the refactor", "3 tests still red")
        self.assertEqual(len(self.phone.sent), 1)
        msg = self.phone.sent[0]
        self.assertEqual((msg["t"], msg["kind"]), ("say", "notice"))
        self.assertIn("paused", msg["text"].lower())
        self.assertIn("finish the refactor", msg["text"])
        self.assertIn("3 tests still red", msg["text"])
        self.assertIs(msg["away"], False)

    def test_an_idle_terminal_is_marked_away(self):
        r = self._repl()
        r._last_activity = time.time() - 10_000  # long gone
        tgglue.notify_escalation(r, "goal", "gap")
        self.assertIs(self.phone.sent[0]["away"], True)

    def test_a_reminder_reads_as_one(self):
        r = self._repl()
        tgglue.notify_escalation(r, "goal", "gap", reminder=True)
        self.assertIn("still paused", self.phone.sent[0]["text"].lower())

    def test_no_phone_is_a_quiet_no_op(self):
        r = self._repl()
        r._tg = None
        tgglue.notify_escalation(r, "goal", "gap")  # must not raise
        self.assertEqual(self.phone.sent, [])

    def test_idle_seconds_reflects_last_activity(self):
        r = self._repl()
        r._last_activity = time.time() - 50
        self.assertGreaterEqual(r._terminal_idle_seconds(), 49)


class PauseWatcher(LoopNotify):
    """A paused loop re-pings the phone, then resumes itself if you never
    answer."""

    def _patch(self, name, fn):
        """Replace a driver function for one test and put it back."""
        prev = getattr(loopdriver, name)
        self.addCleanup(setattr, loopdriver, name, prev)
        setattr(loopdriver, name, fn)

    def _no_rearm(self):
        self._patch("arm_pause_watcher", lambda _a, g, gp: None)

    def _paused_loop(self, r, since):
        from yvsai.core.loop import Loop

        lp = Loop()
        lp.active = True
        lp.paused = True
        lp.paused_at = since
        r.loop = lp
        return lp

    def test_it_re_nags_before_the_resume_timer(self):
        r = self._repl()
        r.settings["loop_nag_every"] = 300
        r.settings["loop_resume_after"] = 1800
        lp = self._paused_loop(r, time.time())  # just paused
        nags = []
        self.addCleanup(
            setattr, tgglue, "notify_escalation", tgglue.notify_escalation
        )
        tgglue.notify_escalation = _bind(
            lambda g, gp, reminder=False: nags.append(reminder)
        )
        self._no_rearm()  # no real timer in the test
        loopdriver.pause_tick(r, "goal", "gap")
        self.assertTrue(lp.paused)  # still paused, still waiting
        self.assertEqual(nags, [True])  # a reminder, not a first ping

    def test_it_resumes_unattended_after_the_timer(self):
        r = self._repl()
        r.settings["loop_resume_after"] = 1800
        lp = self._paused_loop(r, time.time() - 2000)  # long unanswered
        r.loop.bounces = 3
        events = []
        r._remember_turn = lambda m: events.append("note")
        self._patch("reschedule_loop", lambda _a: events.append("resumed"))
        loopdriver.pause_tick(r, "goal", "gap")
        self.assertFalse(lp.paused)  # resumed
        self.assertEqual(lp.bounces, 0)  # the disagreement is dropped
        self.assertEqual(events, ["note", "resumed"])

    def test_it_is_a_noop_once_you_answered(self):
        r = self._repl()
        lp = self._paused_loop(r, time.time())
        lp.paused = False  # you answered; the heartbeat is resuming it
        called = []
        self.addCleanup(
            setattr, tgglue, "notify_escalation", tgglue.notify_escalation
        )
        tgglue.notify_escalation = _bind(lambda *a, **k: called.append("nag"))
        self._patch("reschedule_loop", lambda _a: called.append("resume"))
        loopdriver.pause_tick(r, "goal", "gap")
        self.assertEqual(called, [])  # a late fire does nothing

    def test_never_resumes_when_the_timer_is_zero(self):
        r = self._repl()
        r.settings["loop_resume_after"] = 0  # never auto-resume
        lp = self._paused_loop(r, time.time() - 10_000)  # long gone
        self.addCleanup(
            setattr, tgglue, "notify_escalation", tgglue.notify_escalation
        )
        tgglue.notify_escalation = _bind(lambda *a, **k: None)
        self._no_rearm()
        loopdriver.pause_tick(r, "goal", "gap")
        self.assertTrue(lp.paused)  # stays paused, no matter how long


if __name__ == "__main__":
    unittest.main()
