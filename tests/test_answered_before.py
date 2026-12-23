"""A question the user already answered is not asked again."""

from __future__ import annotations

import os
import tempfile
import unittest

os.environ.setdefault("YVSAI_HOME", tempfile.mkdtemp())

from yvsai.core import harness, provenance  # noqa: E402
from yvsai.tools import ask as A  # noqa: E402


class TheNote(unittest.TestCase):
    def test_it_quotes_the_answer_and_the_time_and_names_the_way_past(self):
        note = harness.answered_before_note(
            "we use port 8319 for guests", "12:04"
        )
        body = provenance.unharness(note)
        self.assertIn("12:04", body)
        self.assertIn("8319", body)
        self.assertIn("ask_anyway", body)
        self.assertLess(len(body), 300)

    def test_a_long_answer_is_cut_to_a_quote(self):
        note = harness.answered_before_note("x" * 500, "12:04")
        body = provenance.unharness(note)
        self.assertLess(len(body), 300)
        self.assertIn("…", body)


class TheTool(unittest.TestCase):
    def setUp(self):
        self.asked = []

        def hook(qs, timeout):
            self.asked.append(qs)
            return [(["the proxy"], "")]

        A.AskUser.ask_hook = staticmethod(hook)
        self.addCleanup(setattr, A.AskUser, "ask_hook", None)
        self.addCleanup(setattr, A.AskUser, "answered_before", None)

    def test_without_the_hook_it_asks(self):
        out = A.AskUser().run(
            question="which port?", header="Port", kind="text"
        )
        self.assertEqual(len(self.asked), 1)
        self.assertNotIn("already", out)

    def test_an_earlier_answer_is_said_and_the_card_stays_down(self):
        A.AskUser.answered_before = staticmethod(
            lambda text: ("guests go through 8319", "12:04")
        )
        out = A.AskUser().run(
            question="which port?", header="Port", kind="text"
        )
        self.assertEqual(self.asked, [])
        self.assertIn("8319", out)
        self.assertIn("12:04", out)
        self.assertTrue(out.lstrip().startswith("<system_note_"))

    def test_ask_anyway_puts_the_card_up(self):
        A.AskUser.answered_before = staticmethod(
            lambda text: ("guests go through 8319", "12:04")
        )
        out = A.AskUser().run(
            question="which port?", header="Port", kind="text", ask_anyway=True
        )
        self.assertEqual(len(self.asked), 1)
        self.assertNotIn("12:04", out)

    def test_nothing_near_asks_as_today(self):
        A.AskUser.answered_before = staticmethod(lambda text: None)
        A.AskUser().run(question="which colour?", header="Colour", kind="text")
        self.assertEqual(len(self.asked), 1)

    def test_a_hook_that_raises_asks(self):
        def boom(text):
            raise RuntimeError("gone")

        A.AskUser.answered_before = staticmethod(boom)
        A.AskUser().run(question="which port?", header="Port", kind="text")
        self.assertEqual(len(self.asked), 1)

    def test_the_schema_declares_ask_anyway(self):
        self.assertIn("ask_anyway", A.AskUser.parameters["properties"])


class TheSessionHook(unittest.TestCase):
    def test_it_reads_the_persons_earlier_turns_by_meaning(self):
        import inspect

        from yvsai.core.session import Session

        src = inspect.getsource(Session._answered_before)
        self.assertIn("person_said(", src)
        self.assertIn("ASK_FLOOR", src)
        init = inspect.getsource(Session.__init__)
        self.assertIn("AskUser.answered_before = ", init)


if __name__ == "__main__":
    unittest.main()
