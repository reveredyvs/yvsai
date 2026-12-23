"""A goal follows the conversation, and a new conversation is not told."""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))


class Carry(unittest.TestCase):
    def setUp(self):
        from yvsai.store import goals

        self.goals = goals
        self._home = os.environ.get("YVSAI_HOME")
        self._scope = os.environ.get("YVSAI_SCOPE")
        os.environ["YVSAI_HOME"] = tempfile.mkdtemp()
        os.environ["YVSAI_SCOPE"] = "github.com/x/y"
        goals._cache.clear()
        self.addCleanup(goals._cache.clear)
        self.addCleanup(self._restore)

    def _restore(self):
        for k, v in (
            ("YVSAI_HOME", self._home),
            ("YVSAI_SCOPE", self._scope),
        ):
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    def test_a_goal_records_the_project_it_was_set_in(self):
        g = self.goals.set_goal("session/1", "ship the rework")
        self.assertEqual(g.project, "github.com/x/y")

    def test_another_session_in_this_project_is_offered_it(self):
        self.goals.set_goal("session/1", "ship the rework")
        got = self.goals.carry_over("session/2")
        self.assertIsNotNone(got)
        self.assertEqual(got[1].text, "ship the rework")

    def test_a_goal_from_another_project_is_not(self):
        self.goals.set_goal("session/1", "someone else's work")
        os.environ["YVSAI_SCOPE"] = "github.com/other/repo"
        self.assertIsNone(self.goals.carry_over("session/2"))

    def test_your_own_session_is_never_offered_to_you(self):
        self.goals.set_goal("session/1", "ship the rework")
        self.assertIsNone(self.goals.carry_over("session/1"))

    def test_the_newest_wins(self):
        import time

        self.goals.set_goal("session/1", "older")
        time.sleep(0.01)
        self.goals.set_goal("session/2", "newer")
        self.assertEqual(self.goals.carry_over("session/9")[1].text, "newer")

    def test_a_row_with_no_project_is_skipped(self):
        """Rows written before `project` existed have ""."""
        self.goals.set_goal("session/1", "from before")
        self.goals._rows("session/1")["open"]["project"] = ""
        self.assertIsNone(self.goals.carry_over("session/2"))

    def test_a_child_goal_is_never_offered(self):
        """A child keys its goal on agent/<id>, not on a session row."""
        self.goals.set_goal(self.goals.agent_scope("abc"), "child work")
        self.assertIsNone(self.goals.carry_over("session/2"))

    def test_the_session_new_placeholder_is_never_offered(self):
        self.goals.set_goal("session/new", "unrouted work")
        self.assertIsNone(self.goals.carry_over("session/2"))

    def test_adopting_moves_it_rather_than_copying(self):
        # Two sessions holding one goal is two places it can be marked
        # done, and the second to look finds one finished and still
        # open.
        self.goals.set_goal("session/1", "ship the rework")
        self.goals.adopt("session/1", "session/2")
        self.assertIsNone(self.goals.current("session/1"))
        self.assertEqual(
            self.goals.current("session/2").text, "ship the rework"
        )

    def test_only_one_copy_exists_after_adopting(self):
        """The first version of this asserted that a third conversation would
        be offered nothing, which is wrong and would have been a bug."""
        self.goals.set_goal("session/1", "ship the rework")
        self.goals.adopt("session/1", "session/2")
        got = self.goals.carry_over("session/3")
        self.assertEqual(got[0], "session/2")
        self.assertIsNone(self.goals.current("session/1"))

    def test_adopting_nothing_is_not_an_error(self):
        # It may have been finished or cleared in the other session
        # between the offer and the answer.
        self.assertIsNone(self.goals.adopt("session/1", "session/2"))

    def test_a_session_that_already_has_one_is_left_alone(self):
        import inspect

        from yvsai import app

        src = inspect.getsource(app.Repl._offer_carried_goal)
        self.assertIn("goals.current(self._goal_scope()) is not None", src)


class TheOfferIsAnswered(unittest.TestCase):
    def test_keep_and_drop_are_both_offered(self):
        import yvsai.commands as C

        C.load()
        cmd = C.get("goal")
        hints = " ".join(i.value for i in cmd.choices(None))
        self.assertIn("keep", hints)
        self.assertIn("drop", hints)

    def test_neither_is_automatic(self):
        """A goal that crossed a session boundary unasked is the leak
        session-keying exists to stop."""
        import inspect

        from yvsai import app

        src = inspect.getsource(app.Repl._offer_carried_goal)
        self.assertIn("self._goal_offer = found", src)
        self.assertNotIn("adopt(", src)


class APrintRunsGoalStaysWithIt(Carry):
    """A `yvsai -p` run is a conversation row of its own, and what a script
    asked it to work towards is not what the next terminal here is for."""

    def row(self, printed: bool):
        from yvsai.store.db import Database

        d = Database()
        return d.new_session("", {"print": True} if printed else {}), d

    def test_it_is_not_offered(self):
        from yvsai.store import db as _db

        sid, d = self.row(printed=True)
        with unittest.mock.patch.object(_db, "_db", d):
            self.goals.set_goal(f"session/{sid}", "review the diff")
            self.assertIsNone(self.goals.carry_over("session/999"))

    def test_the_control_a_terminals_goal_is(self):
        from yvsai.store import db as _db

        sid, d = self.row(printed=False)
        with unittest.mock.patch.object(_db, "_db", d):
            self.goals.set_goal(f"session/{sid}", "ship the rework")
            self.assertIsNotNone(self.goals.carry_over("session/999"))


if __name__ == "__main__":
    unittest.main()
