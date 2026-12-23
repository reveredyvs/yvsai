"""The per-turn notes ride the conversation, not the system prompt."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.core import provenance as P  # noqa: E402
from yvsai.core.client import Message  # noqa: E402
from yvsai.core.session import splice_tail  # noqa: E402

PREFIX = "you are a program"
# Real notes.
A = P.system_note(
    "these files changed on disk since you read them: a.py", kind="stale"
)
B = P.system_note("the world moved while you were idle for 14m", kind="world")


def _conversation():
    return [
        Message("system", PREFIX),
        Message("user", "start"),
        Message("assistant", "done"),
        Message("user", "now do the thing"),
    ]


class TheOnlySystemMessageIsThePrefix(unittest.TestCase):
    """What the translator hoists is what this asserts about."""

    def test_no_note_leaves_as_a_system_message(self):
        out = splice_tail(_conversation(), [A, B])
        self.assertEqual([m.role for m in out].count("system"), 1)

    def test_and_the_one_that_does_is_the_frozen_prefix(self):
        out = splice_tail(_conversation(), [A, B])
        self.assertEqual(out[0].role, "system")
        self.assertEqual(out[0].content, PREFIX)


class ThePositionIsExactlyWhatItWas(unittest.TestCase):
    """The role changes; the argument in `_send`'s comment does not."""

    def test_the_notes_come_before_the_final_user_turn(self):
        out = splice_tail(_conversation(), [A, B])
        self.assertEqual(out[-1].content, "now do the thing")
        self.assertIn(A, out[-2].content)

    def test_both_notes_ride_one_message(self):
        out = splice_tail(_conversation(), [A, B])
        self.assertEqual(len(out), len(_conversation()) + 1)
        self.assertIn(A, out[-2].content)
        self.assertIn(B, out[-2].content)

    def test_a_turn_still_running_gets_them_at_the_end(self):
        # A tool result or an assistant turn last is a turn in
        # progress, and there is no user message to stay behind.
        msgs = _conversation() + [Message("assistant", "thinking")]
        out = splice_tail(msgs, [A])
        self.assertEqual(out[-1].role, "user")
        self.assertIn(A, out[-1].content)

    def test_the_notes_keep_their_order(self):
        out = splice_tail(_conversation(), [A, B])
        body = out[-2].content
        self.assertLess(body.index(A), body.index(B))


class EveryReaderStillKnowsWhoIsSpeaking(unittest.TestCase):
    def test_the_spliced_message_reads_as_harness_text(self):
        out = splice_tail(_conversation(), [A, B])
        self.assertTrue(P.is_harness_text(out[-2].content))

    def test_every_note_in_it_still_collects_the_trailer(self):
        out = splice_tail(_conversation(), [A, B])
        wire = P.stamp_content(out[-2].content, "user")
        self.assertEqual(wire.count(P.INTERNAL_BRIEF), 2)


class Controls(unittest.TestCase):
    def test_an_empty_tail_changes_nothing(self):
        msgs = _conversation()
        self.assertEqual(splice_tail(msgs, []), msgs)

    def test_the_callers_list_is_left_alone(self):
        msgs = _conversation()
        before = list(msgs)
        splice_tail(msgs, [A])
        self.assertEqual(msgs, before)

    def test_the_persons_own_words_are_not_harness_text(self):
        # The control that stops the predicate above passing for the
        # wrong reason.
        out = splice_tail(_conversation(), [A])
        self.assertFalse(P.is_harness_text(out[-1].content))
