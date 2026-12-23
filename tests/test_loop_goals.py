"""The loop and the goal it works toward, against the real goal store."""

from __future__ import annotations

import re
import threading
import types
import unittest
from unittest import mock

from yvsai.core import loopdriver
from yvsai.core.client import Message
from yvsai.core.loop import Invocation, Loop
from yvsai.core.telegram import glue as tgglue
from yvsai.store import goals

SCOPE = "session/77"


def _kinds(app) -> list[str]:
    out = []
    for m in app.history:
        if m.role != "user":
            continue
        k = re.search(r'kind="(\w+)"', str(m.content))
        out.append(k.group(1) if k else "")
    return out


class _Home(unittest.TestCase):
    """A stub app over the real goal store, with the loop's model calls, the
    phone and the screen recorded rather than made."""

    def setUp(self):
        goals._cache.clear()
        self.addCleanup(goals._cache.clear)
        # The whole record, finished goals included: `clear` ends only
        # the open one, and a `done` left by the test before reads as
        # history.
        goals._rows(SCOPE).clear()
        goals._save(SCOPE)
        self.said: list[str] = []
        for fn in ("info", "error", "ok", "warn", "loop_check"):
            p = mock.patch.object(
                loopdriver.render,
                fn,
                lambda text, *a, **k: self.said.append(str(text)),
            )
            p.start()
            self.addCleanup(p.stop)
        self.pinged: list[tuple] = []
        p = mock.patch.object(
            tgglue,
            "notify_escalation",
            lambda app, goal, gap, reminder=False: self.pinged.append(
                (goal, gap)
            ),
        )
        p.start()
        self.addCleanup(p.stop)
        p = mock.patch.object(loopdriver, "ready_to_send", return_value=True)
        p.start()
        self.addCleanup(p.stop)
        self.verdicts: list[str | None] = []
        self.prompts: list[str] = []

        def check(_app, system, prompt):
            self.prompts.append(prompt)
            return self.verdicts.pop(0) if self.verdicts else None

        p = mock.patch.object(loopdriver, "check", check)
        p.start()
        self.addCleanup(p.stop)
        # A step puts the checker in front of the goal tool's `done`,
        # on the class; a stub app's loop is never finished, so it is
        # put back.
        from yvsai.tools.goal import GoalTool

        self.addCleanup(
            setattr, GoalTool, "done_gate", GoalTool.__dict__.get("done_gate")
        )
        p = mock.patch.object(loopdriver, "_drift_measure", lambda *a: None)
        p.start()
        self.addCleanup(p.stop)

    def app(self, smart=False, endless=False, want="ship the parser"):
        s = types.SimpleNamespace()
        s._goal_scope = lambda: SCOPE
        s.loop = Loop()
        s.loop.start(
            Invocation(smart=smart, endless=endless, want=want), 1000.0
        )
        s.todo = types.SimpleNamespace(
            open_items=lambda: [], render=lambda: "(none)"
        )
        s.history = []
        s.client = object()
        s.remote = None
        s.srv = types.SimpleNamespace(
            state=types.SimpleNamespace(running=True)
        )
        s.t = None
        s._interrupt = threading.Event()
        s._tg = None
        s._session_id = None
        s._worker = None
        s.settings = {
            "loop_escalate_after": 3,
            "loop_drift_every": 15,
            "loop_nag_every": 0,
        }
        s._remember_turn = lambda m: s.history.append(m)
        s.turns = []  # what each turn does, in order; default: one tool call

        def reply():
            act = s.turns.pop(0) if s.turns else None
            if act is not None:
                act()
            calls = getattr(s, "calls", [{"id": "1"}])
            s.history.append(Message("assistant", "did it", tool_calls=calls))

        s.reply_to_history = reply
        s.scheduled = []
        s._schedule = lambda fn: s.scheduled.append(fn)
        s.submitted = []
        s._submit = lambda text, **k: s.submitted.append(text)
        return s

    def goal(self, text="ship the parser", checks="run: make test"):
        goals.set_goal(SCOPE, text, by="model")
        if checks:
            goals.set_plan(
                SCOPE,
                route="write it",
                proof="tests",
                checks=checks,
                by="model",
            )


class AGoalHandedToThePersonPausesTheLoop(_Home):
    """`done` refused twice with nothing changed hands the goal to the user,
    and every later `done` is refused at once."""

    def stuck(self):
        self.goal()
        goals.note_refusal(SCOPE, True, ["make test exited 2"])
        goals.note_refusal(SCOPE, False, ["make test exited 2"])
        self.assertEqual(goals.review(SCOPE)["state"], "stuck")

    def test_it_pauses_before_spending_a_turn(self):
        app = self.app()
        self.stuck()
        loopdriver.step(app)
        self.assertTrue(app.loop.paused)
        self.assertTrue(app.loop.active)
        self.assertEqual([m for m in app.history if m.role == "assistant"], [])
        self.assertTrue(any("/goal accept" in s for s in self.said))
        self.assertTrue(self.pinged)

    def test_and_does_not_resume_by_itself(self):
        """Resuming unattended would ask the model for a `done` the store
        refuses before it runs a thing."""
        app = self.app()
        self.stuck()
        loopdriver.step(app)
        self.assertFalse(app.loop.pause_resumable)

    def test_an_endless_loop_is_not_paused(self):
        app = self.app(endless=True)
        self.stuck()
        loopdriver.step(app)
        self.assertFalse(app.loop.paused)


class AClaimEndsTheLoopWaitingOnYou(_Home):
    """A claimed goal is closed for the model and open for the user."""

    def claim(self):
        goals.claim(SCOPE, "the page renders", ["you: open it"], [])

    def test_a_plain_loop_says_it_waits_on_you(self):
        app = self.app()
        self.goal()
        app.turns = [self.claim]
        loopdriver.step(app)
        self.assertFalse(app.loop.active)
        ended = [s for s in self.said if s.startswith("loop ended")]
        self.assertIn("waiting on you", ended[0])
        self.assertIn("/goal accept", ended[0])
        self.assertNotIn("goal met", ended[0])

    def test_a_verified_done_still_ends_a_plain_loop_as_met(self):
        app = self.app()
        self.goal()
        app.turns = [lambda: goals.verified(SCOPE, "make test passed")]
        loopdriver.step(app)
        self.assertFalse(app.loop.active)
        self.assertTrue(any("goal met" in s for s in self.said))


class APlainLoopEndsOnItsGoal(_Home):
    """Moved here from `test_loop_driver.PlainBoundedStop`, whose stubs
    answered `last_done` by call count."""

    def test_no_new_done_keeps_it_going(self):
        app = self.app()
        self.goal()
        goals.verified(SCOPE, "an earlier goal finished before the loop")
        self.goal("ship the parser, the second half")
        loopdriver.step(app)
        self.assertTrue(app.loop.active)

    def test_an_endless_loop_ignores_a_done(self):
        app = self.app(endless=True)
        self.goal()
        app.turns = [lambda: goals.verified(SCOPE, "done")]
        loopdriver.step(app)
        loopdriver.step(app)
        self.assertTrue(app.loop.active)


class WithNoGoalOpenTheLoopAsksForOne(_Home):
    def test_a_turn_with_no_goal_asks_for_a_goal(self):
        """ "Declare it done" of no goal is a `done` the tool refuses; in the
        history 3,598 loop steps ran with no goal open."""
        app = self.app()
        app.loop.iterations = 3
        loopdriver.step(app)
        self.assertEqual(_kinds(app)[-1], "goal_needed")

    def test_a_want_with_a_goal_already_open_names_it(self):
        """The start note was skipped whenever a goal was open, so the want
        reached nothing but the checker."""
        app = self.app(want="NEW WANT")
        goals.set_goal(SCOPE, "an older aim", by="user")
        loopdriver.step(app)
        first = app.history[0].content
        self.assertEqual(_kinds(app)[0], "start")
        self.assertIn("NEW WANT", first)
        self.assertIn("an older aim", first)

    def test_a_loop_on_the_open_goal_starts_on_it(self):
        app = self.app(want="ship the parser")
        app.loop.on_goal = True
        self.goal()
        loopdriver.step(app)
        self.assertEqual(_kinds(app)[0], "advance")


class APauseOnlyYouCanAnswerStopsNagging(_Home):
    """A stuck or idle pause is never resumed by the away timer, and its
    re-ping had no end: the phone told every five minutes, all night."""

    def test_past_the_away_time_it_pings_no_more(self):
        import time

        app = self.app()
        self.goal()
        app.settings.update(loop_nag_every=300, loop_resume_after=1800)
        loopdriver.pause_for_user(app, "ship it", "why", nag=False)
        app.loop.paused_at = time.time() - 1801
        armed = []
        with mock.patch.object(
            loopdriver, "arm_pause_watcher", lambda *a: armed.append(a)
        ):
            loopdriver.pause_tick(app, "ship it", "why")
        self.assertEqual(len(self.pinged), 1)  # the pause's own, no more
        self.assertEqual(armed, [])
        self.assertTrue(app.loop.paused)

    def test_before_it_still_reminds(self):
        import time

        app = self.app()
        self.goal()
        app.settings.update(loop_nag_every=300, loop_resume_after=1800)
        loopdriver.pause_for_user(app, "ship it", "why", nag=False)
        app.loop.paused_at = time.time() - 600
        armed = []
        with mock.patch.object(
            loopdriver, "arm_pause_watcher", lambda *a: armed.append(a)
        ):
            loopdriver.pause_tick(app, "ship it", "why")
        self.assertEqual(len(self.pinged), 2)
        self.assertEqual(len(armed), 1)


class AnIdleLoopPausesForYou(_Home):
    """Text with no tool call counted as progress, so a loop with nothing left
    to do took a turn a second: 46% of every loop prompt token in the history.
    """

    def test_three_idle_turns_pause_a_plain_loop(self):
        app = self.app()
        self.goal()
        app.calls = None
        for _ in range(3):
            loopdriver.step(app)
        self.assertTrue(app.loop.paused)
        self.assertTrue(self.pinged)
        self.assertFalse(app.loop.pause_resumable)

    def test_a_tool_call_resets_the_count(self):
        app = self.app()
        self.goal()
        app.calls = None
        loopdriver.step(app)
        loopdriver.step(app)
        app.calls = [{"id": "9"}]
        loopdriver.step(app)
        app.calls = None
        loopdriver.step(app)
        self.assertFalse(app.loop.paused)

    def test_an_endless_loop_never_pauses_for_it(self):
        app = self.app(endless=True)
        app.calls = None
        for _ in range(6):
            loopdriver.step(app)
        self.assertFalse(app.loop.paused)


class TheEndIsRecorded(_Home):
    def test_finish_writes_why_to_the_trace(self):
        """Why a loop ended was printed and nowhere kept, so the history could
        only guess at 30 of 37 endings."""
        from yvsai.core import trace

        app = self.app()
        seen = []
        with mock.patch.object(
            trace, "event", lambda kind, **kw: seen.append((kind, kw))
        ):
            loopdriver.finish(app, "stopped by you")
        ends = [kw for kind, kw in seen if kind == "loop_end"]
        self.assertEqual(ends[0]["why"], "stopped by you")


if __name__ == "__main__":
    unittest.main()
