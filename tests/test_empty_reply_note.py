"""An empty reply is explained by evidence, not by a guess."""

from __future__ import annotations

import unittest

from yvsai.core.harness import cut_reply_note


class AnEmptyReplyOnAnEmptyWindow(unittest.TestCase):
    """The case on screen."""

    def note(self, **kw):
        return cut_reply_note("stop", "", **kw)

    def test_it_does_not_blame_the_context(self):
        note = self.note(ctx_pct=7).lower()
        self.assertNotIn("large context", note)
        self.assertNotIn("compact", note)

    def test_it_still_says_the_reply_was_empty(self):
        """Saying nothing at all is the bug this note was added for."""
        self.assertIn("empty", self.note(ctx_pct=7).lower())

    def test_it_offers_something_that_might_help(self):
        note = self.note(ctx_pct=7).lower()
        self.assertTrue(
            any(w in note for w in ("again", "model", "provider")),
            f"no remedy offered: {note}",
        )


class AnEmptyReplyOnAFullWindow(unittest.TestCase):
    """Where the original wording was right."""

    def test_a_nearly_full_window_is_named(self):
        """With the number in it."""
        note = cut_reply_note("stop", "", ctx_pct=94).lower()
        self.assertIn("94%", note)
        self.assertIn("window", note)

    def test_and_compaction_is_suggested(self):
        note = cut_reply_note("stop", "", ctx_pct=94).lower()
        self.assertIn("compact", note)

    def test_the_threshold_is_not_so_low_that_it_fires_at_a_third(self):
        note = cut_reply_note("stop", "", ctx_pct=33).lower()
        self.assertNotIn("compact", note)


class WhenReasoningReallyDidConsumeTheBudget(unittest.TestCase):
    def test_a_large_reasoning_spend_is_named(self):
        note = cut_reply_note(
            "stop", "", ctx_pct=5, reasoning_tokens=4000, cap=4096
        ).lower()
        self.assertIn("reasoning", note)

    def test_a_tiny_thought_is_not_blamed_for_anything(self):
        """13 tokens is what was on screen."""
        # A realistic pair: a provider reporting 13 reasoning tokens
        # reports at least 13 completion tokens.
        note = cut_reply_note(
            "stop",
            "",
            ctx_pct=5,
            reasoning_tokens=13,
            completion_tokens=13,
            cap=4096,
        ).lower()
        self.assertNotIn("went to reasoning", note)
        self.assertIn("not enough", note)
        self.assertIn("nothing here explains it", note)

    def test_it_fires_with_no_cap_set_which_is_the_default(self):
        note = cut_reply_note(
            "stop",
            "",
            cap=-1,
            ctx_pct=7,
            reasoning_tokens=419,
            completion_tokens=419,
        ).lower()
        self.assertIn("419 of 419", note)
        self.assertIn("reasoning", note)

    def test_a_small_share_of_an_uncapped_reply_is_not_blamed(self):
        # The control. Firing whenever any reasoning happened would be
        # the same wrong diagnosis pointing the other way.
        note = cut_reply_note(
            "stop",
            "",
            cap=-1,
            ctx_pct=7,
            reasoning_tokens=10,
            completion_tokens=400,
        ).lower()
        self.assertNotIn("went to reasoning", note)


class TheOtherReasonsAreUnchanged(unittest.TestCase):
    """The control."""

    def test_content_filter_still_says_so(self):
        note = cut_reply_note("content_filter", "").lower()
        self.assertIn("content_filter", note)

    def test_a_capped_reply_still_names_the_cap(self):
        note = cut_reply_note("length", "some text", cap=1024).lower()
        self.assertIn("1024", note)

    def test_no_cap_set_says_the_limit_was_the_providers(self):
        note = cut_reply_note("length", "some text", cap=-1).lower()
        self.assertIn("own output limit", note)
        self.assertIn("/set max_tokens", note)
        self.assertNotIn("-1", note)

    def test_a_normal_finished_reply_says_nothing(self):
        self.assertEqual(cut_reply_note("stop", "a real answer"), "")

    def test_it_works_with_no_evidence_at_all(self):
        """Called without the new arguments it must still explain itself."""
        self.assertIn("empty", cut_reply_note("stop", "").lower())


if __name__ == "__main__":
    unittest.main()
