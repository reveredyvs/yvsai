"""A message the user spoke is told to the model as spoken."""

from __future__ import annotations

import inspect
import unittest
from types import SimpleNamespace as NS

from yvsai.core import harness


class TheNote(unittest.TestCase):
    def test_says_it_was_spoken_and_may_be_misheard(self):
        note = harness.voice_note()
        self.assertIn("speech recognition", note)
        self.assertIn("misheard", note)

    def test_is_this_programs_container(self):
        note = harness.voice_note()
        self.assertTrue(note.startswith("<system_note_"))
        self.assertIn('kind="voice"', note)

    def test_names_no_engine(self):
        low = harness.voice_note().lower()
        for name in ("parakeet", "moonshine", "nvidia"):
            self.assertNotIn(name, low)


class TheTurn(unittest.TestCase):
    def test_remembered_ahead_of_the_line_once(self):
        from yvsai.core.session import Session

        kept = []
        s = NS(_voice_said=True, _remember_turn=kept.append)
        Session._voice_context(s)
        self.assertEqual(len(kept), 1)
        self.assertIn('kind="voice"', kept[0].content)
        self.assertFalse(s._voice_said)
        Session._voice_context(s)
        self.assertEqual(len(kept), 1)

    def test_a_typed_line_carries_none(self):
        from yvsai.core.session import Session

        kept = []
        Session._voice_context(NS(_remember_turn=kept.append))
        self.assertEqual(kept, [])

    def test_send_asks_it_before_the_persons_message(self):
        from yvsai.core.session import Session

        src = inspect.getsource(Session._send)
        self.assertLess(
            src.index("self._voice_context()"),
            src.index('self._remember_turn(Message("user", content))'),
        )

    def test_the_line_asks_the_bar(self):
        from yvsai.app import Repl

        self.assertIn("self._spoken(", inspect.getsource(Repl._send_line))

    def test_a_phone_line_never_asks_the_bar(self):
        """The bar holds what the terminal heard; a phone line's spoken words
        are labelled where they are read off the note."""
        from yvsai.app import Repl

        app = NS(
            screen=NS(voice=NS(spoken=lambda line: True)),
        )
        self.assertFalse(Repl._spoken(app, "hello", telegram=True))
        self.assertTrue(Repl._spoken(app, "hello", telegram=False))

    def test_no_bar_no_note(self):
        from yvsai.app import Repl

        self.assertFalse(Repl._spoken(NS(screen=None), "hi", telegram=False))
        self.assertFalse(
            Repl._spoken(NS(screen=NS(voice=None)), "hi", telegram=False)
        )


if __name__ == "__main__":
    unittest.main()
