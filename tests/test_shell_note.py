"""How your own shell commands reach the model."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))


class TheNote(unittest.TestCase):
    def _note(self, wake):
        from yvsai.core.harness import shell_note

        return shell_note("git status", " (exited 0)", "M app.py", wake=wake)

    def test_the_command_and_output_are_both_there(self):
        for wake in (False, True):
            with self.subTest(wake=wake):
                n = self._note(wake)
                self.assertIn("git status", n)
                self.assertIn("M app.py", n)

    def test_it_is_bracketed_like_every_other_program_aside(self):
        self.assertTrue(self._note(False).startswith("<system_note_"))

    def test_it_is_one_short_line(self):
        """A note about a command should not be longer than the command."""
        head = self._note(False).splitlines()[0]
        # The container is not prose. A note about a command should not
        # be longer than the command.
        from yvsai.core import provenance

        self.assertLess(len(provenance.unharness(head)), 90, head)

    def test_quiet_form_says_when_to_speak(self):
        n = self._note(False).lower()
        self.assertIn("help if it failed", n)

    def test_quiet_form_does_not_sound_like_a_point_being_made(self):
        """ "you did not" is the program arguing with the model on your behalf."""
        self.assertNotIn("you did not", self._note(False))

    def test_the_waking_form_asks_for_an_answer(self):
        n = self._note(True).lower()
        self.assertIn("wants your take", n)
        self.assertNotIn("help if it failed", n)

    def test_neither_claims_the_model_ran_it(self):
        for wake in (False, True):
            with self.subTest(wake=wake):
                self.assertIn("the user ran", self._note(wake).lower())

    def test_no_output_is_said_plainly(self):
        from yvsai.core.harness import shell_note

        self.assertIn("(no output)", shell_note("true", "", "", wake=False))


if __name__ == "__main__":
    unittest.main()
