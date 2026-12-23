"""A smart loop's `done` is recorded only when its checker agrees."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_goal_one_key import _OneKey  # noqa: E402


class _Gate(_OneKey):
    def setUp(self):
        super().setUp()
        from yvsai.core import loopdriver
        from yvsai.tools.goal import GoalTool
        from yvsai.tools.registry import registry

        was = registry.tools.get("goal")
        registry.tools["goal"] = GoalTool()
        self.addCleanup(
            lambda: (
                registry.tools.__setitem__("goal", was)
                if was is not None
                else registry.tools.pop("goal", None)
            )
        )
        self.addCleanup(
            setattr, GoalTool, "done_gate", GoalTool.__dict__.get("done_gate")
        )
        self.verdicts: list[str | None] = []
        self.prompts: list[str] = []

        def check(_app, system, prompt, **_kw):
            self.prompts.append(prompt)
            return self.verdicts.pop(0) if self.verdicts else None

        p = mock.patch.object(loopdriver, "check", check)
        p.start()
        self.addCleanup(p.stop)
        self.pinged: list = []
        from yvsai.core.telegram import glue as tgglue

        p = mock.patch.object(
            tgglue,
            "notify_escalation",
            lambda app, goal, gap, reminder=False: self.pinged.append(gap),
        )
        p.start()
        self.addCleanup(p.stop)

    def start(self, s, arg=":ship the parser", checks="review: it reads"):
        from yvsai.commands.loop import cmd_loop
        from yvsai.core import loopdriver

        scope = s._goal_scope()
        self.goals.set_goal(scope, "ship the parser", by="model")
        self.goals.set_plan(
            scope, route="write it", proof="read it", checks=checks, by="model"
        )
        cmd_loop(s, arg)
        self.addCleanup(loopdriver.finish, s, "test over")
        return scope

    def proof(self) -> str:
        """A check the harness settles by reading."""
        path = Path(self.tmp.name) / "parser.py"
        path.write_text("def parse(text):\n    return text\n")
        return f"file: {path} contains def parse"

    def done(self, evidence="parser.py written and read back"):
        """A done with the account a smart loop asks for (test_loop_judge); a
        loop that does not ask for it ignores it."""
        from yvsai.tools.registry import registry

        return registry.dispatch(
            "goal",
            {
                "done": True,
                "evidence": evidence,
                "asked": "the parser",
                "did": "wrote parser.py",
                "not_done": "nothing",
            },
        )


class NothingIsRecordedUntilTheCheckerAgrees(_Gate):
    def test_a_disagreement_records_nothing_and_says_why(self):
        s = self.session(row=7)
        scope = self.start(s, "smart :ship the parser")
        self.verdicts = ["GAP the error path is untested"]
        out = self.done()
        self.assertTrue(out.startswith("error: not done"), out)
        self.assertIn("the error path is untested", out)
        self.assertEqual(self.goals.current(scope).text, "ship the parser")
        self.assertIsNone(self.goals.last_done(scope))
        self.assertIsNone(self.goals.review(scope))
        self.assertTrue(s.loop.active)
        self.assertFalse(s.loop.paused)

    def test_an_agreement_records_it_and_quotes_the_checker(self):
        s = self.session(row=7)
        scope = self.start(s, "smart :ship the parser")
        self.verdicts = ["MET every path reads right"]
        out = self.done()
        self.assertIsNone(self.goals.current(scope))
        self.assertEqual(self.goals.last_done(scope).text, "ship the parser")
        self.assertIn("every path reads right", out)
        self.assertIn("agreed", out)

    def test_a_verified_done_is_gated_too(self):
        s = self.session(row=7)
        scope = self.start(s, "smart :ship the parser", checks=self.proof())
        self.verdicts = ["GAP nothing exercises the parser"]
        out = self.done()
        self.assertTrue(out.startswith("error: not done"), out)
        self.assertIsNotNone(self.goals.current(scope))

    def test_the_checker_reads_what_the_harness_checked(self):
        s = self.session(row=7)
        self.start(s, "smart :ship the parser", checks="review: it reads")
        self.verdicts = ["GAP no"]
        self.done()
        self.assertIn("it reads", self.prompts[0])
        self.assertIn("parser.py written and read back", self.prompts[0])

    def test_checks_that_fail_never_reach_the_checker(self):
        s = self.session(row=7)
        self.start(s, "smart :ship the parser", checks="run: false")
        out = self.done()
        self.assertTrue(out.startswith("error: not done"), out)
        self.assertEqual(self.prompts, [])

    def test_nothing_is_added_to_the_conversation_inside_the_call(self):
        """A message appended mid-call sits between the assistant's call and
        its reply, which a strict host refuses outright."""
        s = self.session(row=7)
        self.start(s, "smart :ship the parser")
        before = len(s.history)
        self.verdicts = ["GAP one", "GAP two", "GAP three", "MET ok"]
        s.settings["loop_escalate_after"] = 3
        for _ in range(3):
            self.done()
        s.loop.paused = False
        self.done()
        self.assertEqual(len(s.history), before)

    def test_the_checkers_model_is_not_named_to_the_model(self):
        from yvsai.core import loopdriver

        s = self.session(row=7)
        self.start(s, "smart :ship the parser")
        s.settings["loop_checker"] = "acme:frontier-9"
        self.verdicts = ["GAP no"]
        out = self.done()
        self.assertNotIn("frontier-9", out)
        self.assertIn("frontier-9", loopdriver.checker_label(s))


class OnlyASmartLoopGates(_Gate):
    def test_a_plain_loop_records_at_once(self):
        s = self.session(row=7)
        scope = self.start(s, ":ship the parser")
        self.done()
        self.assertEqual(self.prompts, [])
        self.assertIsNotNone(self.goals.last_done(scope))

    def test_no_loop_no_gate(self):
        s = self.session(row=7)
        scope = s._goal_scope()
        self.goals.set_goal(scope, "ship the parser", by="model")
        self.goals.set_plan(
            scope, route="w", proof="r", checks="review: it reads", by="model"
        )
        self.done()
        self.assertEqual(self.prompts, [])
        self.assertIsNotNone(self.goals.last_done(scope))

    def test_the_gate_goes_with_the_loop(self):
        from yvsai.core import loopdriver
        from yvsai.tools.goal import GoalTool

        s = self.session(row=7)
        scope = self.start(s, "smart :ship the parser")
        loopdriver.finish(s, "stopped by you")
        # Off the class, not only answering None: a hook left on it
        # holds the old session, and the next loop's would be the
        # second.
        self.assertIsNone(GoalTool.done_gate)
        self.done()
        self.assertEqual(self.prompts, [])
        self.assertIsNotNone(self.goals.last_done(scope))

    def test_a_step_installs_it_for_a_loop_it_did_not_start(self):
        """A loop restored, or started by anything but the command."""
        from yvsai.core import loopdriver
        from yvsai.tools.goal import GoalTool

        s = self.session(row=7)
        self.start(s, "smart :ship the parser")
        GoalTool.done_gate = None
        s._tg = None
        s.reply_to_history = lambda: None
        loopdriver.step(s)
        self.verdicts = ["GAP no"]
        self.assertTrue(self.done().startswith("error: not done"))


class WhatTheCheckerSaidRidesAnEnvelope(_Gate):
    """The goal tool's answer is the model's own bookkeeping and goes unwrapped
    (`provenance.NOT_DATA`); the checker's verdict and a provider's refusal
    inside it are not."""

    def _split(self, out: str, needle: str):
        opened = out.find("<untrusted_data_")
        self.assertGreater(opened, 0, out)
        self.assertGreater(out.find(needle), opened, out)
        return out[:opened]

    def test_a_disagreement(self):
        s = self.session(row=7)
        self.start(s, "smart :ship the parser")
        self.verdicts = ["GAP the error path is untested"]
        ours = self._split(self.done(), "the error path is untested")
        self.assertIn("Close that gap", ours)

    def test_an_agreement(self):
        s = self.session(row=7)
        self.start(s, "smart :ship the parser")
        self.verdicts = ["MET every path reads right"]
        out = self.done()
        self._split(out, "every path reads right")
        # A sibling after the program's note, never inside it
        closed = out.find("</system_note_")
        self.assertGreater(closed, 0, out)
        self.assertLess(closed, out.find("<untrusted_data_"), out)

    def test_a_refusal(self):
        s = self.session(row=7)
        self.start(s, "smart :ship the parser")
        self.verdicts = [None]
        s.loop.unrun = "the checker's model refused the request: HTTP 400"
        ours = self._split(self.done(), "HTTP 400")
        self.assertIn("Tell the user", ours)


class WhenTheCheckerDoesNotAnswer(_Gate):
    def test_it_could_not_run_records_nothing_and_pauses_for_you(self):
        s = self.session(row=7)
        scope = self.start(s, "smart :ship the parser")
        self.verdicts = [None]
        out = self.done()
        self.assertTrue(out.startswith("error: not done"), out)
        self.assertIn("could not run", out)
        self.assertIsNotNone(self.goals.current(scope))
        self.assertTrue(s.loop.paused)
        self.assertEqual(s.loop.bounces, 0)

    def test_the_model_is_told_why_and_to_say_so_first(self):
        """The model in test1290 said the check could not run and then "I can't
        read the loop settings to see why it failed"."""
        s = self.session(row=7)
        self.start(s, "smart :ship the parser")
        self.verdicts = [None]
        s.loop.unrun = "the provider refused the request: HTTP 400 no model"
        out = self.done()
        self.assertIn("HTTP 400 no model", out)
        self.assertIn("Tell the user", out)
        self.assertIn("first", out)
        self.assertIn("/loop checker", out)

    def test_the_screen_row_says_why_too(self):
        from yvsai.core import loopdriver

        s = self.session(row=7)
        self.start(s, "smart :ship the parser")
        self.verdicts = [None]
        s.loop.unrun = "the provider refused the request: HTTP 400 no model"
        rows: list[str] = []
        with mock.patch.object(
            loopdriver.render,
            "loop_check",
            lambda text, t, tone="note": rows.append(text),
        ):
            self.done()
        self.assertTrue(any("HTTP 400 no model" in r for r in rows), rows)

    def test_esc_records_nothing_and_counts_nothing(self):
        s = self.session(row=7)
        scope = self.start(s, "smart :ship the parser")
        self.verdicts = [None]
        s._interrupt.set()
        self.addCleanup(s._interrupt.clear)
        out = self.done()
        self.assertTrue(out.startswith("error: not done"), out)
        self.assertIsNotNone(self.goals.current(scope))
        self.assertFalse(s.loop.paused)
        self.assertEqual(s.loop.bounces, 0)


class DisagreementsAreTheLoops(_Gate):
    def test_they_are_not_the_goals_refusals(self):
        """Two goal refusals hand the goal to the user as stuck."""
        s = self.session(row=7)
        scope = self.start(s, "smart :ship the parser")
        self.verdicts = ["GAP one", "GAP two"]
        self.done("first try")
        self.done("second try")
        self.assertIsNone(self.goals.review(scope))
        self.assertEqual(self.goals.refusals(scope)[0], 0)
        self.assertEqual(s.loop.bounces, 2)

    def test_the_limit_pauses_for_you_and_says_so(self):
        s = self.session(row=7)
        self.start(s, "smart :ship the parser")
        s.settings["loop_escalate_after"] = 2
        self.verdicts = ["GAP one", "GAP still"]
        self.done("first try")
        out = self.done("second try")
        self.assertTrue(s.loop.paused)
        self.assertIn("user", out)
        self.assertEqual(self.pinged[-1], "GAP still")

    def test_an_agreement_resets_the_count(self):
        s = self.session(row=7)
        self.start(s, "smart, endless :ship the parser".replace(",", ""))
        self.verdicts = ["GAP one", "MET fine"]
        self.done("first try")
        self.done("second try")
        self.assertEqual(s.loop.bounces, 0)


class AnAgreedDoneEndsTheLoop(_Gate):
    def settle(self, s):
        from yvsai.core import loopdriver

        loopdriver.settle(s, s._goal_scope())

    def test_it_ends_saying_the_checker_agreed(self):
        s = self.session(row=7)
        self.start(s, "smart :ship the parser", checks=self.proof())
        self.verdicts = ["MET fine"]
        self.done()
        self.settle(s)
        self.assertFalse(s.loop.active)
        ended = [
            ln for ln in self.out.getvalue().splitlines() if "loop ended" in ln
        ]
        self.assertIn("checker agreed", ended[-1])
        self.assertNotIn("/goal accept", ended[-1])

    def test_a_claim_says_what_is_still_yours(self):
        """The checker reads; it cannot do what a `review:` line asked of the
        user, and its yes is not theirs."""
        s = self.session(row=7)
        scope = self.start(s, "smart :ship the parser")
        self.verdicts = ["MET fine"]
        self.done()
        self.settle(s)
        self.assertFalse(s.loop.active)
        self.assertEqual(self.goals.review(scope)["state"], "claimed")
        ended = [
            ln for ln in self.out.getvalue().splitlines() if "loop ended" in ln
        ]
        self.assertIn("checker agreed", ended[-1])
        self.assertIn("/goal accept", ended[-1])

    def test_an_endless_loop_carries_on(self):
        s = self.session(row=7)
        self.start(s, "smart endless :ship the parser")
        self.verdicts = ["MET fine"]
        self.done()
        self.settle(s)
        self.assertTrue(s.loop.active)


class TheModelIsToldHowItWorks(unittest.TestCase):
    """The 17:50 run stalled on a model waiting for a checker that only runs on
    a done: what the model is told has to say which comes first."""

    def test_a_smart_loop_says_marking_done_calls_the_checker(self):
        from yvsai.core import loop

        for note in (
            loop.start_note("ship it", checked=True),
            loop.start_note("ship it", "an aim", checked=True),
            loop.advance_note(3, "ship it", [], checked=True),
        ):
            self.assertIn("checker", note)
            self.assertIn("mark it done", note)
            # The account a smart done is refused without
            # (test_loop_judge), named before the first refusal
            # rather than by it.
            for field in ("`asked`", "`did`", "`not_done`"):
                self.assertIn(field, note)

    def test_a_plain_loop_does_not(self):
        from yvsai.core import loop

        self.assertNotIn("checker", loop.start_note("ship it"))
        self.assertNotIn("checker", loop.advance_note(3, "ship it", []))


if __name__ == "__main__":
    unittest.main()
