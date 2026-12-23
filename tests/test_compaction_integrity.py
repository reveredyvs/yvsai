"""Did the summary keep what the summary was asked to keep."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.core import compaction as comp  # noqa: E402
from yvsai.core.client import Message  # noqa: E402

WHOLE = """\
## Outstanding
Port the parser.

## Goal
Ship the release.

## Constraints & preferences
No new dependencies.

## Done
1. READ parser.py — ok [read_file]

## State
cwd /tmp

## Blocked
None.
"""

# Same summary with one section's heading gone entirely
DROPPED = WHOLE.replace(
    "## Constraints & preferences\nNo new dependencies.\n\n", ""
)


def _history(n: int = 60, chars: int = 3000) -> list[Message]:
    out = [Message("user", "start"), Message("assistant", "ok")]
    out.append(Message("user", "never touch the vendored directory"))
    for i in range(n):
        out.append(Message("assistant", f"turn {i} " + "x" * chars))
        out.append(Message("user", f"reply {i} " + "y" * chars))
    out.append(Message("user", "and now?"))
    out.append(Message("assistant", "here"))
    return out


def _compact(summary: str):
    return comp.compact(
        _history(), summarize=lambda _p: summary, ctx_limit=32768
    )


class TheSectionsAreChecked(unittest.TestCase):
    def test_a_complete_summary_is_missing_nothing(self):
        self.assertEqual(comp.missing_sections(WHOLE), [])

    def test_a_dropped_heading_is_named(self):
        self.assertEqual(
            comp.missing_sections(DROPPED), ["Constraints & preferences"]
        )

    def test_an_empty_section_counts_as_missing(self):
        empty = WHOLE.replace("Port the parser.", "   ")
        self.assertIn("Outstanding", comp.missing_sections(empty))

    def test_none_is_an_answer_and_not_a_failure(self):
        """The control, and the one that decides whether this is usable."""
        tidy = WHOLE.replace("Port the parser.", "None.")
        self.assertEqual(comp.missing_sections(tidy), [])


class WhatHappensWhenItFails(unittest.TestCase):
    def test_a_complete_summary_is_left_alone(self):
        new, st = _compact(WHOLE)
        self.assertTrue(st["ok"])
        self.assertEqual(st["missing"], [])
        self.assertNotIn("## Recovered", str(new[2].content))

    def test_a_dropped_section_is_reported(self):
        _new, st = _compact(DROPPED)
        self.assertTrue(st["ok"], "it must still compact")
        self.assertEqual(st["missing"], ["Constraints & preferences"])

    def test_the_users_own_words_come_back_verbatim(self):
        new, _st = _compact(DROPPED)
        block = str(new[2].content)
        self.assertIn("## Recovered", block)
        self.assertIn("never touch the vendored directory", block)

    def test_it_still_shrinks(self):
        """A repair that gave the window back is not a repair."""
        _new, st = _compact(DROPPED)
        self.assertLess(st["after"], st["before"])


class TheSalvageIsBounded(unittest.TestCase):
    def test_it_does_not_quote_a_previous_summary_back(self):
        """The block carries the user role so it does not collide with the
        tail."""
        old = Message("user", comp.SUMMARY_PREAMBLE + "\nold summary text")
        quotes = comp._user_quotes([old, Message("user", "real")], 1200)
        self.assertNotIn("old summary text", quotes)
        self.assertIn("real", quotes)

    def test_it_stops_at_the_budget(self):
        msgs = [Message("user", "z" * 900) for _ in range(10)]
        self.assertLessEqual(
            len(comp._user_quotes(msgs, comp.SALVAGE_BUDGET)),
            comp.SALVAGE_BUDGET + 40,
        )

    def test_the_budget_buys_statements_not_one_long_paste(self):
        """The rule that a realistic history forced."""
        msgs = [
            Message("user", "no new dependencies"),
            Message("user", "here is the log: " + "x" * 4000),
        ]
        quotes = comp._user_quotes(msgs, comp.SALVAGE_BUDGET)
        self.assertIn("no new dependencies", quotes)

    def test_a_tie_goes_to_the_newer_message(self):
        msgs = [
            Message("user", "OLD " + "a" * 400),
            Message("user", "NEW " + "b" * 400),
        ]
        kept = comp._user_quotes(msgs, comp.QUOTE_CAP + 20)
        self.assertIn("NEW", kept)
        self.assertNotIn("OLD", kept)

    def test_the_output_reads_in_the_order_it_was_said(self):
        msgs = [
            Message("user", "first thing"),
            Message("user", "second thing that is somewhat longer"),
        ]
        kept = comp._user_quotes(msgs, comp.SALVAGE_BUDGET)
        self.assertLess(kept.index("first"), kept.index("second"))


class ItCountsTheReasoningItReplaces(unittest.TestCase):
    """Compaction is the one place reasoning is dropped by design."""

    def _hist_with_reasoning(self, thoughts: int):
        out = [Message("user", "start"), Message("assistant", "ok")]
        for i in range(30):
            m = Message("assistant", f"turn {i} " + "x" * 3000)
            if i < thoughts:
                m.reasoning = f"weighing {i}"
            out.append(m)
            out.append(Message("user", f"reply {i} " + "y" * 3000))
        out += [Message("user", "and now?"), Message("assistant", "here")]
        return out

    def test_it_counts_the_thoughts_in_the_summarised_middle(self):
        _new, st = comp.compact(
            self._hist_with_reasoning(5),
            summarize=lambda _p: WHOLE,
            ctx_limit=32768,
        )
        self.assertTrue(st["ok"])
        self.assertEqual(st["dropped_thoughts"], 5)

    def test_no_reasoning_reports_zero(self):
        # The control: the counter cannot fire on a history that
        # carried no thought.
        _new, st = comp.compact(
            self._hist_with_reasoning(0),
            summarize=lambda _p: WHOLE,
            ctx_limit=32768,
        )
        self.assertEqual(st["dropped_thoughts"], 0)

    def test_a_noop_compaction_reports_nothing_replaced(self):
        # The early returns (fits comfortably, nothing in the middle)
        # do not claim to have dropped a thought.
        history = [Message("user", "hi"), Message("assistant", "hello")]
        _new, st = comp.compact(
            history, summarize=lambda _p: WHOLE, ctx_limit=32768
        )
        self.assertFalse(st["ok"])
        self.assertEqual(st.get("dropped_thoughts", 0), 0)


if __name__ == "__main__":
    unittest.main()
