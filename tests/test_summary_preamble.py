"""What the summary block has to say, and what may never change about it."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

HEAD = "[EARLIER CONVERSATION — REFERENCE ONLY]"


class TheHeadIsFixed(unittest.TestCase):
    """Four readers key on it, and none of them shares a constant with the
    others."""

    def test_the_first_line_is_the_one_they_all_expect(self):
        from yvsai.core.compaction import SUMMARY_PREAMBLE

        self.assertEqual(SUMMARY_PREAMBLE.split("\n")[0], HEAD)

    def test_rewind_still_recognises_it(self):
        from yvsai.core import rewind
        from yvsai.core.compaction import SUMMARY_PREAMBLE

        self.assertTrue(SUMMARY_PREAMBLE.startswith(rewind.SUMMARY_HEAD))

    def test_and_so_does_the_forty_character_probe(self):
        """`SUMMARY_PREAMBLE[:40]` is what two call sites match on."""
        from yvsai.core.compaction import SUMMARY_PREAMBLE

        self.assertTrue(SUMMARY_PREAMBLE[:40].startswith(HEAD))


class ItSaysWhatBackgroundActuallyMeans(unittest.TestCase):
    def body(self) -> str:
        from yvsai.core.compaction import SUMMARY_PREAMBLE

        return SUMMARY_PREAMBLE.lower()

    def test_it_still_says_the_summary_is_not_an_instruction(self):
        """The control."""
        b = self.body()
        self.assertIn("background", b)
        self.assertIn("not", b)

    def test_sharing_a_topic_is_not_a_reason_to_resume(self):
        self.assertIn("topic", self.body())

    def test_a_reversal_below_the_fold_ends_the_work_above_it(self):
        b = self.body()
        self.assertTrue(
            any(w in b for w in ("undo", "stop", "redirect")),
            "nothing says a reversal in the new message ends summarised work",
        )

    def test_it_does_not_claim_anything_about_memory(self):
        """Theirs does, and theirs has to: memory sits beside the summary in
        their volatile tier."""
        self.assertNotIn("memory", self.body())


if __name__ == "__main__":
    unittest.main()
