"""Compaction summarised its own summary, every round."""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

PRIOR = """## Outstanding
fix the walker

## Goal
ship the rework

## Constraints & preferences
- never use bash for reads
- commit with a pathspec

## Done
1. read paths.py
"""

FRESH = """## Outstanding
None.

## Goal
ship it

## Constraints & preferences
- prefer grep

## Done
2. patched glob
"""


class SectionsMergeByWhatTheyMean(unittest.TestCase):
    def merged(self) -> str:
        from yvsai.core.compaction import merge_summaries

        return merge_summaries(PRIOR, FRESH)

    def test_constraints_accumulate(self):
        """A preference stated once holds until contradicted."""
        m = self.merged()
        self.assertIn("never use bash for reads", m)
        self.assertIn("commit with a pathspec", m)
        self.assertIn("prefer grep", m)

    def test_done_appends_in_order(self):
        m = self.merged()
        self.assertLess(m.index("read paths.py"), m.index("patched glob"))

    def test_the_state_sections_are_replaced(self):
        # Outstanding, Goal, State and Blocked are claims about NOW.
        m = self.merged()
        self.assertIn("ship it", m)
        self.assertNotIn("fix the walker", m)

    def test_nothing_to_carry_returns_the_new_one(self):
        from yvsai.core.compaction import merge_summaries

        self.assertEqual(merge_summaries("", FRESH), FRESH)

    def test_an_unheaded_summary_is_not_destroyed(self):
        from yvsai.core.compaction import merge_summaries

        self.assertEqual(merge_summaries("just prose", FRESH), FRESH)

    def test_done_is_trimmed_oldest_first(self):
        """`## Done` is pure history, so it is the only section with a budget."""
        from yvsai.core.compaction import DONE_BUDGET, merge_summaries

        old = "## Done\n" + "\n".join(
            f"{i}. did a thing " + "x" * 60 for i in range(200)
        )
        m = merge_summaries(old, "## Done\n999. the newest thing")
        self.assertIn("999. the newest thing", m)
        kept = {ln.split(".", 1)[0] for ln in m.splitlines() if "." in ln}
        self.assertNotIn("0", kept)
        self.assertNotIn("1", kept)
        self.assertLess(len(m), DONE_BUDGET * 2)


class ThePriorSummaryLeavesTheMiddle(unittest.TestCase):
    def setUp(self):
        self._home = os.environ.get("YVSAI_HOME")
        os.environ["YVSAI_HOME"] = tempfile.mkdtemp()
        self.addCleanup(self._restore)

    def _restore(self):
        if self._home is None:
            os.environ.pop("YVSAI_HOME", None)
        else:
            os.environ["YVSAI_HOME"] = self._home

    def run_compact(self):
        from yvsai.core.client import Message
        from yvsai.core.compaction import (
            SUMMARY_END,
            SUMMARY_PREAMBLE,
            compact,
        )

        self.seen = []
        h = [Message("user", "start"), Message("assistant", "ok")]
        h.append(Message("user", SUMMARY_PREAMBLE + PRIOR + SUMMARY_END))
        # Enough to be worth compacting: below tail_budget * 1.5 the
        # answer is "fits comfortably", which is correct and is not
        # what this class is testing.
        h += [Message("user", f"turn {i} " + "x" * 900) for i in range(60)]
        h += [Message("user", "recent"), Message("assistant", "reply")]

        def fake(prompt):
            self.seen.append(prompt)
            return FRESH

        return compact(h, summarize=fake, ctx_limit=32768)

    def test_it_is_never_sent_back_as_source(self):
        """Feeding it back would make every round a summary of a summary, which
        is the cascade."""
        self.run_compact()
        self.assertTrue(self.seen)
        self.assertNotIn("never use bash for reads", self.seen[0])

    def test_the_carry_is_reported(self):
        _new, st = self.run_compact()
        self.assertTrue(st["ok"])
        self.assertTrue(st["carried"])

    def test_the_old_constraints_survive_into_the_new_summary(self):
        from yvsai.core.compaction import SUMMARY_PREAMBLE

        new, _st = self.run_compact()
        body = next(
            m.content
            for m in new
            if isinstance(m.content, str)
            and m.content.startswith(SUMMARY_PREAMBLE[:40])
        )
        self.assertIn("never use bash for reads", body)
        self.assertIn("prefer grep", body)

    def test_only_one_summary_is_left(self):
        # Two would be two records of the same conversation, and the
        # older one would be summarised on the next round anyway.
        from yvsai.core.compaction import SUMMARY_PREAMBLE

        new, _st = self.run_compact()
        n = sum(
            1
            for m in new
            if isinstance(m.content, str)
            and m.content.startswith(SUMMARY_PREAMBLE[:40])
        )
        self.assertEqual(n, 1)


class BigResultsGoToDisk(unittest.TestCase):
    """Raw tool output costs more context than its information is worth, and
    summarising it is lossy in the one direction that cannot be undone."""

    def setUp(self):
        self._home = os.environ.get("YVSAI_HOME")
        os.environ["YVSAI_HOME"] = tempfile.mkdtemp()
        self.addCleanup(self._restore)

    def _restore(self):
        if self._home is None:
            os.environ.pop("YVSAI_HOME", None)
        else:
            os.environ["YVSAI_HOME"] = self._home

    def out(self):
        from yvsai.core.client import Message
        from yvsai.core.compaction import externalise

        return externalise(
            [
                Message("tool", "y" * 4000, tool_call_id="1", name="grep"),
                Message("tool", "short", tool_call_id="2", name="glob"),
                Message(
                    "tool", "z" * 3000, tool_call_id="3", name="skill_load"
                ),
                Message("assistant", "prose " * 900),
            ]
        )

    def test_a_big_result_becomes_a_path(self):
        msgs, n = self.out()
        self.assertEqual(n, 1)
        self.assertIn("written to", msgs[0].content)

    def test_the_content_is_on_disk_intact(self):
        msgs, _n = self.out()
        import re

        path = re.search(r"written to (.+?); its head", msgs[0].content)[1]
        self.assertEqual(len(Path(path).read_text()), 4000)

    def test_a_head_of_it_stays_visible(self):
        msgs, _n = self.out()
        self.assertIn("yyy", msgs[0].content)

    def test_a_small_result_is_untouched(self):
        msgs, _n = self.out()
        self.assertEqual(msgs[1].content, "short")

    def test_a_protected_result_is_never_spilled(self):
        """A skill body is a procedure the model was told to follow for the
        rest of the task, not output it glanced at."""
        msgs, _n = self.out()
        self.assertTrue(msgs[2].content.startswith("zzz"))

    def test_an_assistant_turn_is_not_a_tool_result(self):
        msgs, _n = self.out()
        self.assertTrue(msgs[3].content.startswith("prose"))

    def test_the_pairing_survives(self):
        # A tool result with no tool_call_id is rejected outright by a
        # strict host, and compaction's own pair arithmetic assumes it.
        msgs, _n = self.out()
        self.assertEqual(msgs[0].tool_call_id, "1")
        self.assertEqual(msgs[0].name, "grep")


if __name__ == "__main__":
    unittest.main()
