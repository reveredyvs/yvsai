"""Nobody there to ask is not the same as being told no."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.tools import permissions  # noqa: E402


class TheRemedyDependsOnWhetherAnyoneIsThere(unittest.TestCase):
    def setUp(self):
        self._was = permissions.approvals.unattended
        self.addCleanup(
            setattr, permissions.approvals, "unattended", self._was
        )

    def test_at_a_desk_it_says_ask_them(self):
        permissions.approvals.unattended = False
        said = permissions.refusal_message(permissions.UNANSWERED)
        self.assertEqual(said, permissions.UNANSWERED_MESSAGE)
        self.assertIn("ask them to confirm", said.lower())

    def test_away_it_says_carry_on(self):
        permissions.approvals.unattended = True
        said = permissions.refusal_message(permissions.UNANSWERED)
        self.assertEqual(said, permissions.AWAY_MESSAGE)
        self.assertIn("carry on with the rest", said.lower())

    def test_a_denial_is_a_denial_either_way(self):
        """The control."""
        for away in (True, False):
            permissions.approvals.unattended = away
            self.assertEqual(
                permissions.refusal_message("deny"), permissions.DENIAL_MESSAGE
            )

    def test_neither_of_them_approves_anything(self):
        for away in (True, False):
            permissions.approvals.unattended = away
            said = permissions.refusal_message(permissions.UNANSWERED)
            self.assertTrue(said.startswith("BLOCKED"))
        self.assertFalse(permissions.approved(permissions.UNANSWERED))

    def test_carrying_on_is_not_a_route_around_the_gate(self):
        said = permissions.AWAY_MESSAGE.lower()
        self.assertIn("another way", said)
        self.assertIn("nobody said no", said)
        self.assertIn("still needing approval", said)


class AQuestionNobodyAnsweredIsWrittenDown(unittest.TestCase):
    def setUp(self):
        self.keep = list(permissions.approvals.deferred)
        permissions.approvals.deferred.clear()
        self.addCleanup(
            lambda: (
                permissions.approvals.deferred.clear(),
                permissions.approvals.deferred.extend(self.keep),
            )
        )

    def test_it_records_the_command_and_the_reason(self):
        permissions.approvals.note_deferred("rm -rf build", "recursive delete")
        _when, cmd, why = permissions.approvals.deferred[-1]
        self.assertEqual(cmd, "rm -rf build")
        self.assertEqual(why, "recursive delete")

    def test_the_list_is_bounded(self):
        """A night of unattended work must not grow a list nobody bounded."""
        for i in range(permissions.DEFERRED_KEEP + 25):
            permissions.approvals.note_deferred(f"cmd {i}")
        self.assertEqual(
            len(permissions.approvals.deferred), permissions.DEFERRED_KEEP
        )

    def test_the_newest_are_the_ones_kept(self):
        for i in range(permissions.DEFERRED_KEEP + 5):
            permissions.approvals.note_deferred(f"cmd {i}")
        self.assertEqual(permissions.approvals.deferred[-1][1], "cmd 54")


class ThePersonIsToldOncePerBatch(unittest.TestCase):
    """A record nothing displays is the mistake AWAY_MESSAGE spent its whole
    life being: written, correct, and reached by nothing."""

    def setUp(self):
        permissions.approvals.deferred.clear()
        permissions.approvals.take_deferred_news()
        self.addCleanup(permissions.approvals.deferred.clear)

    def test_nothing_deferred_says_nothing(self):
        self.assertEqual(permissions.approvals.take_deferred_news(), 0)

    def test_it_counts_what_piled_up(self):
        for i in range(3):
            permissions.approvals.note_deferred(f"cmd {i}")
        self.assertEqual(permissions.approvals.take_deferred_news(), 3)

    def test_taking_it_clears_it(self):
        """Once per batch."""
        permissions.approvals.note_deferred("cmd")
        permissions.approvals.take_deferred_news()
        self.assertEqual(permissions.approvals.take_deferred_news(), 0)

    def test_the_count_survives_the_list_being_trimmed(self):
        for i in range(permissions.DEFERRED_KEEP + 10):
            permissions.approvals.note_deferred(f"cmd {i}")
        self.assertEqual(
            permissions.approvals.take_deferred_news(),
            permissions.DEFERRED_KEEP + 10,
        )

    def test_the_command_is_registered(self):
        from yvsai.commands import all_commands, load

        load()
        self.assertIn("deferred", [c.name for c in all_commands()])


if __name__ == "__main__":
    unittest.main()
