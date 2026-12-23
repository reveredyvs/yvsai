"""A note may not say something the harness cannot see."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.core import harness as H  # noqa: E402

EDIT = True


class TheVerifyNudgeSeesWhatTheProgramCanSee(unittest.TestCase):
    """The flagship, and the two kinds of blind are different."""

    def test_a_bare_turn_still_fires(self):
        # The control. Edited code, called nothing at all.
        self.assertTrue(H.verify_after_edit_note(EDIT, []))

    def test_a_shell_command_still_silences_it(self):
        self.assertEqual(H.verify_after_edit_note(EDIT, ["bash"]), "")

    def test_reading_a_finished_job_is_a_check_it_can_see(self):
        # `make test` in the background last turn, its result read this
        # turn.
        self.assertEqual(H.verify_after_edit_note(EDIT, ["job_status"]), "")

    def test_an_mcp_tool_is_the_other_kind_of_blind(self):
        note = H.verify_after_edit_note(EDIT, ["context7__query-docs"])
        self.assertTrue(note)
        self.assertNotIn("ran nothing to check", note)

    def test_and_it_says_so_rather_than_guessing(self):
        note = H.verify_after_edit_note(EDIT, ["context7__query-docs"])
        self.assertIn("cannot tell", note.lower())

    def test_the_bare_turn_claims_only_what_it_saw(self):
        note = H.verify_after_edit_note(EDIT, [])
        self.assertNotIn("you edited", note.lower())
        self.assertIn("no command ran", note.lower())

    def test_a_named_check_is_still_named(self):
        note = H.verify_after_edit_note(EDIT, [], checks="make test")
        self.assertIn("make test", note)

    def test_nothing_fires_on_a_turn_that_wrote_no_code(self):
        self.assertEqual(H.verify_after_edit_note(False, []), "")


class TheResearchNudgeDoesNotClaimWhatItCannotRead(unittest.TestCase):
    def test_a_search_with_no_fetch_still_fires(self):
        self.assertTrue(H.research_more_note(True, False))

    def test_but_it_does_not_assert_that_nothing_was_read(self):
        note = H.research_more_note(True, False)
        self.assertNotIn("read no source", note.lower())

    def test_it_says_what_it_actually_observed(self):
        note = H.research_more_note(True, False)
        self.assertIn("no fetch", note.lower())

    def test_a_fetch_still_silences_it(self):
        self.assertEqual(H.research_more_note(True, True), "")

    def test_and_no_search_never_fires(self):
        self.assertEqual(H.research_more_note(False, False), "")


class TheCommitNudgeNamesItsOwnLimit(unittest.TestCase):
    def test_a_commit_with_no_recognised_runner_fires(self):
        self.assertTrue(H.commit_without_test_note(["git commit -m x"], EDIT))

    def test_it_does_not_claim_no_test_was_run(self):
        # `_TEST_RE` is a best-effort list.
        note = H.commit_without_test_note(["git commit -m x"], EDIT)
        self.assertNotIn("without running a test", note.lower())

    def test_a_recognised_runner_still_silences_it(self):
        self.assertEqual(
            H.commit_without_test_note(["make test", "git commit -m x"], EDIT),
            "",
        )

    def test_and_a_turn_with_no_commit_never_fires(self):
        self.assertEqual(H.commit_without_test_note(["ls"], EDIT), "")

    def test_a_red_run_gets_its_own_sentence(self):
        self.assertNotEqual(H.COMMIT_OVER_RED_NOTE, H.COMMIT_WITHOUT_TEST_NOTE)
        self.assertIn("did not pass", H.COMMIT_OVER_RED_NOTE)
        self.assertNotIn("no command", H.COMMIT_OVER_RED_NOTE.lower())


class TheSignoffNudgeDropsWhatItNeverKnew(unittest.TestCase):
    """Two of its three clauses were asserted from no evidence: it is handed
    `has_goal`, `wrote`, `calls` and the reply, and none of those says what
    ran."""

    def fire(self) -> str:
        return H.no_goal_done_note(
            "All done — the fix is in.", has_goal=False, wrote=True, calls=4
        )

    def test_it_still_fires(self):
        self.assertTrue(self.fire())

    def test_it_no_longer_claims_no_test_ran(self):
        self.assertNotIn("no test run", self.fire().lower())

    def test_nor_that_no_output_was_checked(self):
        self.assertNotIn("no output checked", self.fire().lower())

    def test_it_keeps_the_one_thing_it_does_know(self):
        # There is no goal.
        self.assertIn("goal", self.fire().lower())

    def test_a_goal_already_set_still_silences_it(self):
        self.assertEqual(
            H.no_goal_done_note(
                "All done.", has_goal=True, wrote=True, calls=4
            ),
            "",
        )

    def test_and_a_reply_that_does_not_sign_off_never_fires(self):
        self.assertEqual(
            H.no_goal_done_note(
                "Next I will read the file.",
                has_goal=False,
                wrote=True,
                calls=4,
            ),
            "",
        )


class NoneOfThemAddressesTheModelAsASuspect(unittest.TestCase):
    """The register half, pinned once rather than per note."""

    def notes(self) -> list[str]:
        return [
            H.verify_after_edit_note(EDIT, []),
            H.verify_after_edit_note(EDIT, ["context7__query-docs"]),
            H.verify_after_edit_note(EDIT, [], checks="make test"),
            H.research_more_note(True, False),
            H.commit_without_test_note(["git commit -m x"], EDIT),
            H.no_goal_done_note(
                "All done.", has_goal=False, wrote=True, calls=4
            ),
        ]

    def test_not_one_of_them_opens_by_naming_a_failure(self):
        for note in self.notes():
            self.assertTrue(note, "a note under test stopped firing")
            opener = note.lstrip().removeprefix("[System:").lstrip().lower()
            self.assertFalse(
                opener.startswith(("you ", "you'", "your ")),
                f"still accusatory: {opener[:60]}",
            )

    def test_they_still_name_the_thing_that_closes_the_gap(self):
        # The control. A note that only observes and asks for nothing
        # is a note that costs tokens and changes no behaviour.
        for note in self.notes():
            self.assertTrue(
                any(
                    w in note.lower()
                    for w in ("run", "read", "set ", "fetch", "say")
                ),
                f"observes and asks for nothing: {note[:80]}",
            )
