"""A failing read-only call, trivially reworded, gets one sentence."""

from __future__ import annotations

import os
import tempfile
import unittest

os.environ.setdefault("YVSAI_HOME", tempfile.mkdtemp())

from yvsai.core import harness, provenance  # noqa: E402


class TheNote(unittest.TestCase):
    def test_it_is_a_short_observation(self):
        note = harness.reworded_note()
        self.assertTrue(note.startswith("<system_note_"))
        body = provenance.unharness(note)
        self.assertLess(len(body), 300)
        self.assertIn("worded differently", body)
        self.assertNotIn("BLOCKED", body)


class TheDecision(unittest.TestCase):
    def test_a_different_key_above_the_floor_is_a_rewording(self):
        self.assertTrue(harness.reworded("a", "b", 0.95))

    def test_the_same_key_is_the_exact_guards_business(self):
        self.assertFalse(harness.reworded("a", "a", 0.99))

    def test_below_the_floor_or_unmeasured_is_nothing(self):
        self.assertFalse(harness.reworded("a", "b", 0.5))
        self.assertFalse(harness.reworded("a", "b", None))


class TheTurnLoop(unittest.TestCase):
    def test_it_speaks_once_on_the_failed_path_and_blocks_nothing(self):
        import inspect

        from yvsai.core.session import Session

        src = inspect.getsource(Session._send)
        self.assertIn("reworded_note(", src)
        # After the failure is charged, never in place of the result.
        # The last charge is the run's own; the gate's refusals charge
        # earlier.
        self.assertLess(
            src.rindex("charge_failure("),
            src.index("reworded_note("),
        )
        self.assertIn("reworded_said", src)


if __name__ == "__main__":
    unittest.main()
