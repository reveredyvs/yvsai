"""The terminal window is named after the conversation."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path
from types import SimpleNamespace as NS

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))


class TheScreenNamesTheWindow(unittest.TestCase):
    def test_set_title_goes_through_the_output(self):
        from yvsai.ui.screen import Screen

        seen = []
        fake = NS(app=NS(output=NS(set_title=seen.append)))
        Screen.set_title(fake, "A Fine Conversation")
        self.assertEqual(seen, ["✦ yvsai · A Fine Conversation"])

    def test_a_blank_title_falls_back_to_the_program_name(self):
        from yvsai.ui.screen import Screen

        seen = []
        fake = NS(app=NS(output=NS(set_title=seen.append)))
        Screen.set_title(fake, "")
        self.assertEqual(seen, ["✦ yvsai"])


class TheHook(unittest.TestCase):
    def test_the_repl_forwards_to_the_screen(self):
        from yvsai.app import Repl

        seen = []
        app = NS(screen=NS(set_title=seen.append))
        Repl._titled(app, "Named")
        self.assertEqual(seen, ["Named"])

    def test_a_headless_session_does_nothing(self):
        from yvsai.core.session import Session

        Session._titled(NS(screen=None), "Named")  # must not raise

    def test_the_repl_with_no_screen_does_nothing(self):
        from yvsai.app import Repl

        Repl._titled(NS(screen=None), "Named")


class ItIsDueAgainEveryNMessages(unittest.TestCase):
    def due(self, n, done):
        from yvsai.store.settings import title_due

        return title_due(n, done)

    def test_the_first_two_are_as_before(self):
        self.assertTrue(self.due(6, 0))
        self.assertFalse(self.due(7, 1))
        self.assertTrue(self.due(30, 1))

    def test_then_every_title_every_messages(self):
        from yvsai.store.settings import TITLE_AT, TITLE_EVERY

        last = TITLE_AT[-1]
        self.assertFalse(self.due(last + 1, 2))
        self.assertTrue(self.due(last + TITLE_EVERY, 2))
        self.assertFalse(self.due(last + TITLE_EVERY + 1, 3))
        self.assertTrue(self.due(last + 2 * TITLE_EVERY, 3))

    def test_a_name_you_gave_is_never_retitled(self):
        from yvsai.store.settings import PINNED

        for n in (31, 80, 400):
            with self.subTest(n=n):
                self.assertFalse(self.due(n, PINNED))


if __name__ == "__main__":
    unittest.main()


class ANameYouGaveSurvivesResume(unittest.TestCase):
    """/save pinned the title for the life of the process and no longer:
    /resume reset the counter to two, and with a cadence past two the
    auto-titler would have renamed a conversation somebody named."""

    def setUp(self):
        import os
        import tempfile

        from tests import sandbox_home

        home = Path(tempfile.mkdtemp(prefix="yvsai-named-"))
        sandbox_home(self, home)
        os.makedirs(home, exist_ok=True)

    def test_the_row_remembers_a_person_named_it(self):
        from yvsai.store import settings as store
        from yvsai.store.db import db

        sid = db().new_session(model="m")
        self.assertFalse(db().is_named(sid))
        store.name_conversation(sid, "mytest")
        self.assertTrue(db().is_named(sid))
        # An automatic title does not lift the pin.
        db().set_title(sid, "Something The Model Wrote")
        self.assertTrue(db().is_named(sid))

    def test_resume_pins_a_named_one_and_not_the_rest(self):
        from yvsai.store import settings as store

        self.assertEqual(
            store.titles_written_on_resume(named=True), store.PINNED
        )
        self.assertEqual(
            store.titles_written_on_resume(named=False), len(store.TITLE_AT)
        )
