"""What a goal is after `done`: verified, claimed, verifying or stuck."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tests"))

from test_goal import _Store  # noqa: E402


class _Framed(_Store):
    def setUp(self):
        super().setUp()
        self.g.set_goal(self.scope, "ship the parser", by="model")
        self.g.set_plan(
            self.scope,
            route="write it, test it",
            proof="the suite is green",
            checks="run: make test\nyou: try a real file",
            rules=["never push"],
            by="model",
        )


class AClaimIsFinishedAndWaitsForThePerson(_Framed):
    """Finished as far as the model and the harness can tell, so `/loop` sees
    it finish and the model stops working on it; and the user's to accept or
    send back, so it is never reported as verified."""

    def claim(self):
        return self.g.claim(
            self.scope, "suite green at 14:02", ["✓ run: make test"], []
        )

    def test_a_claim_closes_the_goal_and_marks_it(self):
        self.assertIsNone(self.claim())
        self.assertIsNone(self.g.current(self.scope))
        self.assertEqual(self.g.last_done(self.scope).text, "ship the parser")
        self.assertEqual(self.g.review(self.scope)["state"], "claimed")

    def test_the_mark_sits_beside_the_goal_never_inside_it(self):
        """Every older build reads `Goal(**done[-1])`; a key it does not know
        raises there."""
        self.claim()
        row = self.g._rows(self.scope)
        self.assertNotIn("review", row["done"][-1])

    def test_accept_keeps_it_finished_and_clears_the_mark(self):
        self.claim()
        self.assertIsNotNone(self.g.accept(self.scope))
        self.assertIsNone(self.g.review(self.scope))
        self.assertEqual(self.g.last_done(self.scope).text, "ship the parser")

    def test_reopen_puts_the_whole_goal_back(self):
        self.claim()
        back = self.g.reopen(self.scope)
        self.assertEqual(back.text, "ship the parser")
        self.assertEqual(back.route, "write it, test it")
        self.assertEqual(back.rules, ["never push"])
        self.assertEqual(back.evidence, "")
        self.assertIsNone(self.g.review(self.scope))
        self.assertIsNone(self.g.last_done(self.scope))

    def test_the_block_says_it_waits_for_the_person(self):
        self.claim()
        block = self.g.block(self.scope)
        self.assertIn("ship the parser", block)
        self.assertIn("try a real file", block)
        self.assertIn("user", block)

    def test_a_new_goal_sets_the_claim_aside(self):
        self.claim()
        self.g.set_goal(self.scope, "something else", by="model")
        self.assertIsNone(self.g.review(self.scope))

    def test_verified_leaves_no_mark(self):
        self.assertIsNone(self.g.verified(self.scope, "green"))
        self.assertIsNone(self.g.review(self.scope))
        self.assertEqual(self.g.block(self.scope), "")


class TwoRefusalsWithNothingChangedGoToThePerson(_Framed):
    def test_one_refusal_is_one(self):
        self.assertEqual(self.g.note_refusal(self.scope, True, ["✗ x"]), 1)
        self.assertIsNone(self.g.review(self.scope))

    def test_a_second_with_nothing_changed_is_stuck(self):
        self.g.note_refusal(self.scope, True, ["✗ x"])
        self.assertEqual(self.g.note_refusal(self.scope, False, ["✗ x"]), 2)
        self.assertEqual(self.g.review(self.scope)["state"], "stuck")
        self.assertIsNotNone(self.g.current(self.scope))

    def test_work_in_between_starts_the_count_again(self):
        """A model that edits between refusals is working, not looping."""
        self.g.note_refusal(self.scope, True, ["✗ x"])
        self.assertEqual(self.g.note_refusal(self.scope, True, ["✗ x"]), 1)
        self.assertIsNone(self.g.review(self.scope))

    def test_reopen_sends_a_stuck_goal_back_with_a_clean_count(self):
        self.g.note_refusal(self.scope, True, ["✗ x"])
        self.g.note_refusal(self.scope, False, ["✗ x"])
        self.assertIsNotNone(self.g.reopen(self.scope))
        self.assertIsNone(self.g.review(self.scope))
        self.assertEqual(self.g.refusals(self.scope)[0], 0)

    def test_accept_closes_a_stuck_goal_on_the_persons_word(self):
        self.g.note_refusal(self.scope, True, ["✗ x"])
        self.g.note_refusal(self.scope, False, ["✗ x"])
        done = self.g.accept(self.scope)
        self.assertEqual(done.text, "ship the parser")
        self.assertIsNone(self.g.current(self.scope))
        self.assertIn("accepted by the user", done.evidence)

    def test_the_open_goal_note_stops_asking_for_done(self):
        self.g.note_refusal(self.scope, True, ["✗ x"])
        self.g.note_refusal(self.scope, False, ["✗ x"])
        g = self.g.current(self.scope)
        note = self.g.open_goal_note(g.text, g.proof, g.checks)
        self.assertIn("with the user", note)
        self.assertNotIn("mark it done", note)


class ChecksChangedAfterTheWorkStartedAreKept(_Framed):
    """The model can rewrite the standard it is about to be judged by."""

    def test_a_change_keeps_what_they_were(self):
        self.g.set_plan(self.scope, checks="run: true", by="model")
        was = self.g.checks_changed(self.scope)
        self.assertIn("make test", was["checks"])

    def test_the_first_original_is_the_one_kept(self):
        self.g.set_plan(self.scope, checks="run: ruff check .", by="model")
        self.g.set_plan(self.scope, checks="run: true", by="model")
        self.assertIn("make test", self.g.checks_changed(self.scope)["checks"])

    def test_naming_them_the_first_time_is_not_a_change(self):
        self.g.set_goal(self.scope, "fresh aim", by="model")
        self.g.set_plan(self.scope, checks="run: make test", by="model")
        self.assertIsNone(self.g.checks_changed(self.scope))


class TheBlockSaysWhoSettlesEachCheck(_Framed):
    def test_each_line_with_its_settler(self):
        block = self.g.block(self.scope)
        self.assertIn("run: make test", block)
        self.assertIn("the harness runs it", block)
        self.assertIn("the user does it", block)


class ThePersonSettlesAClaimFromTheCommand(unittest.TestCase):
    """`/goal accept` and `/goal reopen`, through the real command and a real
    Session."""

    def setUp(self):
        from test_goal_one_key import _OneKey

        self.k = _OneKey("run")
        self.k.setUpClass()
        self.addCleanup(self.k.tearDownClass)
        self.k.setUp()
        self.addCleanup(self.k.doCleanups)
        self.s = self.k.session(row=5)
        self.scope = self.s._goal_scope()
        self.g = self.k.goals
        self.got = []
        self.s._submit = lambda text, **kw: self.got.append(text)
        self.s.screen = object()

    def claimed(self):
        self.g.set_goal(self.scope, "ship the parser", by="model")
        self.g.set_plan(
            self.scope, checks="run: ls -d /\nyou: open it", by="model"
        )
        self.g.claim(
            self.scope,
            "green",
            ["✓ run: ls -d / — passed", "… you: open it — the user does it"],
            [],
        )

    def said(self):
        return self.k.out.getvalue()

    def test_show_says_it_waits_and_how_to_answer(self):
        self.claimed()
        self.k.goal(self.s, "")
        self.assertIn("claimed", self.said())
        self.assertIn("/goal accept", self.said())
        self.assertIn("you: open it", self.said())

    def test_accept_keeps_it_closed_and_wakes_nothing(self):
        self.claimed()
        self.k.goal(self.s, "accept")
        self.assertIsNone(self.g.review(self.scope))
        self.assertIsNone(self.g.current(self.scope))
        self.assertEqual(self.got, [])

    def test_reopen_puts_it_back_and_starts_the_work(self):
        self.claimed()
        self.k.goal(self.s, "reopen the page still 404s")
        self.assertEqual(self.g.current(self.scope).text, "ship the parser")
        self.assertEqual(self.got, ["\x00jobs"])
        note = str(self.s.history[-1].content)
        self.assertIn('kind="goal_reopened"', note)
        self.assertIn("the page still 404s", note)

    def test_with_nothing_waiting_both_say_so(self):
        self.g.set_goal(self.scope, "ship the parser", by="model")
        self.k.goal(self.s, "accept")
        self.k.goal(self.s, "reopen")
        self.assertIn("nothing is waiting on you", self.said())
        self.assertIsNotNone(self.g.current(self.scope))

    def test_checks_typed_without_kinds_are_read_and_said(self):
        self.g.set_goal(self.scope, "ship the parser", by="user")
        self.k.goal(self.s, "checks make test")
        self.assertEqual(self.g.current(self.scope).checks, "run: make test")
        self.assertIn("run: make test", self.said())

    def test_a_check_that_cannot_fail_is_refused_at_the_command_too(self):
        self.g.set_goal(self.scope, "ship the parser", by="user")
        self.k.goal(self.s, "checks make test | grep -q ok")
        self.assertEqual(self.g.current(self.scope).checks, "")
        self.assertIn("grep", self.said())


if __name__ == "__main__":
    unittest.main()
