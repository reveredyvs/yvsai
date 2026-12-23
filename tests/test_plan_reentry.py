from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.core import harness  # noqa: E402
from yvsai.core import provenance  # noqa: E402
from yvsai.tools import plan  # noqa: E402

SPEC_A = "# Spec A\n\nMake the fetch tool honest about truncation.\n"
SPEC_B = "# Spec B\n\nSomething else entirely.\n"
PLAN_A = "# Plan A\n\n1. Edit core/readable.py\n"


class PlanFiles(unittest.TestCase):
    def setUp(self):
        self.clean()
        self.addCleanup(self.clean)

    def clean(self):
        for f in (plan.spec_path(), plan.plan_path(), plan._marker()):
            try:
                f.unlink()
            except OSError:
                pass

    def write_spec(self, text, append=False):
        return plan.SpecWrite().run(text=text, append=append)


class TheApprovalIsOfTheTextThatWasApproved(PlanFiles):
    def test_an_untouched_spec_stays_approved(self):
        # The control. Every other test here is about withdrawal, and
        # one that withdrew on everything would pass all of them.
        self.write_spec(SPEC_A)
        plan.approve()
        self.assertTrue(plan.spec_approved())
        self.assertEqual(plan.stage(), "plan")

    def test_replacing_the_spec_withdraws_it(self):
        self.write_spec(SPEC_A)
        plan.approve()
        self.write_spec(SPEC_B)
        self.assertFalse(plan.spec_approved())
        self.assertEqual(plan.stage(), "spec")

    def test_adding_to_it_withdraws_it_too(self):
        # Appending after approval changes the text the user read just
        # as a replacement does. It is a rarer path and it costs
        # nothing to be right about.
        self.write_spec(SPEC_A)
        plan.approve()
        self.write_spec("One more thing.\n", append=True)
        self.assertFalse(plan.spec_approved())

    def test_writing_the_plan_does_not_withdraw_it(self):
        self.write_spec(SPEC_A)
        plan.approve()
        plan.PlanWrite().run(text=PLAN_A)
        self.assertTrue(plan.spec_approved())

    def test_a_rewrite_that_lands_the_same_text_keeps_it(self):
        # The rule is about the TEXT, not about the act of writing.
        self.write_spec(SPEC_A)
        plan.approve()
        self.write_spec(SPEC_A)
        self.assertTrue(plan.spec_approved())

    def test_a_marker_from_before_this_change_still_reads_approved(self):
        # A migration is not a mistake.
        self.write_spec(SPEC_A)
        plan._marker().parent.mkdir(parents=True, exist_ok=True)
        plan._marker().write_text("approved\n")
        self.assertTrue(plan.spec_approved())

    def test_no_write_by_the_model_can_grant_an_approval(self):
        self.write_spec(SPEC_A)
        self.assertFalse(plan.spec_approved())
        self.write_spec(SPEC_A, append=True)
        plan.PlanWrite().run(text=PLAN_A)
        self.assertFalse(plan.spec_approved())


class TheDocumentShownIsTheOneBeingWritten(PlanFiles):
    """The bug the digest exists for, driven through the real tools."""

    def setUp(self):
        super().setUp()
        self.shown = []
        self.ask = plan.AskForApproval()
        self.ask.show_hook = lambda k, b, s: self.shown.append((k, b))

    def test_a_new_spec_after_a_finished_cycle_is_what_gets_shown(self):
        self.write_spec(SPEC_A)
        plan.approve()
        plan.PlanWrite().run(text=PLAN_A)
        plan.approve()  # the plan is approved; the work runs; time passes

        # Back in plan mode for something else.
        self.write_spec(SPEC_B)
        self.ask.run(summary="what is wanted")

        kind, body = self.shown[-1]
        self.assertEqual(kind, "spec")
        self.assertIn("Spec B", body)
        self.assertNotIn("Plan A", body)

    def test_and_plan_write_is_locked_again_until_it_is_approved(self):
        self.write_spec(SPEC_A)
        plan.approve()
        self.write_spec(SPEC_B)
        out = plan.PlanWrite().run(text="1. do a thing")
        self.assertTrue(out.startswith("BLOCKED"), out)


class TheBriefSaysWhatIsOnDisk(PlanFiles):
    """`plan_brief()` is the door `plan_note(first=True)` goes through."""

    def test_a_fresh_entry_gets_the_method_unchanged(self):
        self.assertEqual(harness.plan_brief(), harness.PLAN_BRIEF)

    def test_it_never_claims_a_lock_that_is_open(self):
        self.write_spec(SPEC_A)
        plan.approve()
        got = harness.plan_brief()
        self.assertNotIn("plan_write stays locked", got)

    def test_and_says_what_is_actually_on_disk(self):
        self.write_spec(SPEC_A)
        plan.approve()
        plan.PlanWrite().run(text=PLAN_A)
        got = harness.plan_brief()
        self.assertIn("plan_write", got)
        self.assertIn("spec_write", got)

    def test_it_names_the_route_back_to_the_first_stage(self):
        # The one imperative. A note that says "these may not be yours"
        # and stops has handed the model a problem with no move.
        self.write_spec(SPEC_A)
        plan.approve()
        got = harness.plan_brief()
        self.assertIn("spec_write", got)
        self.assertIn("approval", got.lower())

    def test_the_brief_and_the_reminder_never_disagree(self):
        said_now = ("plan_write is locked", "plan_write stays locked")
        for approved in (False, True):
            self.clean()
            self.write_spec(SPEC_A)
            if approved:
                plan.approve()
            with self.subTest(approved=approved):
                brief = harness.plan_brief()
                rem = harness.PLAN_REMINDER()
                claims = [
                    any(s in text for s in said_now) for text in (brief, rem)
                ]
                self.assertEqual(
                    claims, [not approved, not approved], f"{brief}\n{rem}"
                )

    def test_whichever_it_returns_is_one_note(self):
        for approved in (False, True):
            self.clean()
            self.write_spec(SPEC_A)
            if approved:
                plan.approve()
            with self.subTest(approved=approved):
                got = harness.plan_brief().strip()
                self.assertTrue(got.startswith("<system_note_"))
                self.assertEqual(
                    len(provenance.NOTE_OPEN.findall(got)),
                    1,
                    "two containers is half a note in each",
                )

    def test_the_turn_goes_through_it(self):
        # `plan_note(first=True)` returning the frozen constant
        # directly is exactly the bug, and it would survive every test
        # above.
        self.write_spec(SPEC_A)
        plan.approve()
        from yvsai.tools import permissions as perms

        was = perms.approvals.session_mode
        perms.approvals.session_mode = "plan"
        try:
            self.assertNotIn(
                "plan_write stays locked", harness.plan_note(first=True)
            )
        finally:
            perms.approvals.session_mode = was


if __name__ == "__main__":
    unittest.main()
