"""A message typed mid-turn, delivered at the next step rather than the last."""

from __future__ import annotations

import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

os.environ.setdefault("YVSAI_HOME", tempfile.mkdtemp())

from yvsai.core.harness import interject_note, split_queued


class OnlyMessagesGoToTheModel(unittest.TestCase):
    def test_plain_text_goes_now(self):
        send, keep = split_queued(["use the other file"])
        self.assertEqual(send, ["use the other file"])
        self.assertEqual(keep, [])

    def test_a_slash_command_is_left_for_the_end(self):
        send, keep = split_queued(["/compact"])
        self.assertEqual(send, [])
        self.assertEqual(keep, ["/compact"])

    def test_a_bang_command_is_left_too(self):
        send, keep = split_queued(["!ls"])
        self.assertEqual(send, [])
        self.assertEqual(keep, ["!ls"])

    def test_the_prefix_goes_and_the_rest_keeps_its_order(self):
        # Not "filter the commands out": that reorders what someone
        # typed, so a message meant to follow /compact arrives before
        # it.
        send, keep = split_queued(["one", "two", "/compact", "three"])
        self.assertEqual(send, ["one", "two"])
        self.assertEqual(keep, ["/compact", "three"])

    def test_a_command_first_holds_everything(self):
        send, keep = split_queued(["/new", "then do this"])
        self.assertEqual(send, [])
        self.assertEqual(keep, ["/new", "then do this"])

    def test_nothing_queued_sends_nothing(self):
        self.assertEqual(split_queued([]), ([], []))

    def test_blank_lines_are_not_messages(self):
        send, keep = split_queued(["   ", "real"])
        self.assertEqual(send, ["real"])
        self.assertEqual(keep, [])


class ItSaysWhenItArrived(unittest.TestCase):
    def test_it_is_bracketed(self):
        # HARNESS promises square brackets mean this program talking.
        self.assertTrue(interject_note("hi").startswith("<system_note_"))

    def test_it_carries_the_message_verbatim(self):
        self.assertIn(
            "use the other file", interject_note("use the other file")
        )

    def test_it_does_not_order_the_model_to_continue(self):
        """Most of what people type mid-turn is "no, stop, wrong file"."""
        low = interject_note("x").lower()
        for wrong in ("carry on", "keep going", "continue anyway", "ignore"):
            self.assertNotIn(wrong, low)

    def test_it_does_not_order_the_model_to_stop_either(self):
        low = interject_note("x").lower()
        self.assertNotIn("abandon", low)
        self.assertNotIn("start over", low)

    def test_the_note_is_shorter_than_a_short_message(self):
        # A note about a thing should be shorter than the thing.
        self.assertLess(len(interject_note("")), 300)


class TheDrainRespectsEscape(unittest.TestCase):
    def _repl(self, queued, interrupted=False):
        # Only the one method under test; constructing a whole Repl
        # would boot memory, lessons and the command table for nothing.
        from yvsai.app import Repl

        r = object.__new__(Repl)
        r._queued = list(queued)
        r._interrupt = threading.Event()
        if interrupted:
            r._interrupt.set()
        return r

    def test_taking_empties_the_queue(self):
        r = self._repl(["one", "two"])
        self.assertEqual(r._take_queued(), ["one", "two"])
        self.assertEqual(r._queued, [])

    def test_an_interrupted_turn_delivers_nothing(self):
        r = self._repl(["one"], interrupted=True)
        self.assertEqual(r._take_queued(), [])

    def test_and_leaves_it_for_the_composer(self):
        r = self._repl(["one"], interrupted=True)
        r._take_queued()
        self.assertEqual(r._queued, ["one"])

    def test_a_held_command_stays_queued(self):
        r = self._repl(["one", "/compact"])
        self.assertEqual(r._take_queued(), ["one"])
        self.assertEqual(r._queued, ["/compact"])

    def test_a_held_command_keeps_its_place_at_the_front(self):
        r = self._repl(["one", "/compact"])
        r._take_queued()
        r._queued.append("after")
        self.assertEqual(r._queued, ["/compact", "after"])

    def test_a_message_arriving_between_drains_is_not_lost(self):
        r = self._repl(["one"])
        r._take_queued()
        r._queued.append("late")
        self.assertEqual(r._take_queued(), ["late"])

    def test_a_message_arriving_DURING_the_drain_is_not_lost(self):
        """The UI thread appends while the worker drains, and there is no lock."""
        # The module `_take_queued` resolves the name from. It moved to
        # core/session.py with the turn loop.
        import yvsai.core.session as ses_mod

        r = self._repl(["one"])
        real = ses_mod.split_queued

        def racing(items):
            r._queued.append("typed a moment later")
            return real(items)

        ses_mod.split_queued = racing
        try:
            self.assertEqual(r._take_queued(), ["one"])
        finally:
            ses_mod.split_queued = real
        self.assertEqual(
            r._queued,
            ["typed a moment later"],
            "the second message was dropped between read and rebind",
        )


class TheNoticeSaysWhatWillHappen(unittest.TestCase):
    def test_it_no_longer_promises_the_end_of_the_turn(self):
        src = (
            Path(__file__).resolve().parents[1] / "src/yvsai/app.py"
        ).read_text()
        self.assertNotIn("sends when this turn finishes", src)


if __name__ == "__main__":
    unittest.main()
