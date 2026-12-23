"""A call that keeps succeeding with the same answer is still a loop."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.core.harness import same_result
from yvsai.tools import permissions  # noqa: E402


class ItCountsIdenticalAnswers(unittest.TestCase):
    def setUp(self):
        self.same: dict = {}

    def test_the_first_answer_is_never_touched(self):
        out, spoke = same_result(self.same, "read:a", "file body")
        self.assertEqual(out, "file body")
        self.assertFalse(spoke)

    def test_the_second_identical_answer_is_noted_not_blocked(self):
        same_result(self.same, "read:a", "body")
        out, spoke = same_result(self.same, "read:a", "body")
        self.assertTrue(spoke)
        self.assertTrue(out.startswith("body"), "the result still arrives")
        self.assertIn("<system_note_", out)

    def test_the_third_is_blocked_and_says_what_to_do_instead(self):
        for _ in range(2):
            same_result(self.same, "read:a", "body")
        out, spoke = same_result(self.same, "read:a", "body")
        self.assertTrue(spoke)
        self.assertTrue(out.lstrip().lower().startswith("blocked"))
        self.assertNotIn("body", out, "the block replaces the result")
        # Written as instruction rather than diagnosis, like every
        # other guard message here.
        self.assertIn("use the result already provided", out.lower())

    def test_a_different_answer_resets_the_count(self):
        """The point is *no progress*, not repetition."""
        same_result(self.same, "read:a", "body")
        same_result(self.same, "read:a", "body")
        out, spoke = same_result(self.same, "read:a", "body v2")
        self.assertFalse(spoke)
        self.assertEqual(out, "body v2")

    def test_two_different_calls_are_counted_apart(self):
        same_result(self.same, "read:a", "same text")
        out, spoke = same_result(self.same, "read:b", "same text")
        self.assertFalse(spoke, "a different call is not a repeat")
        self.assertEqual(out, "same text")

    def test_it_keeps_counting_past_the_block(self):
        for _ in range(4):
            same_result(self.same, "read:a", "body")
        out, _spoke = same_result(self.same, "read:a", "body")
        self.assertIn("5", out)


class TheSetIsWrittenDownOnce(unittest.TestCase):
    """A guard keyed to "read-only" needs the same list, and two lists of one
    thing disagree the first time either is edited."""

    def test_the_read_only_tools_are_a_shared_constant(self):
        for name in ("read_file", "grep", "glob", "list_dir", "compute"):
            self.assertIn(name, permissions.READ_ONLY_TOOLS)

    def test_nothing_that_changes_the_world_is_in_it(self):
        """The control."""
        for name in ("write_file", "edit_file", "bash", "fetch"):
            self.assertNotIn(name, permissions.READ_ONLY_TOOLS)


if __name__ == "__main__":
    unittest.main()
