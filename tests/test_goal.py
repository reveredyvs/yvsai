"""What this project is for, kept where the conversation cannot lose it."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))


class _Store(unittest.TestCase):
    def setUp(self):
        import os

        from yvsai.store import goals

        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.prev = os.environ.get("YVSAI_HOME")
        os.environ["YVSAI_HOME"] = self.tmp.name
        self.addCleanup(self._restore)
        self.g = goals
        # The store caches the file in a module global, which is right
        # for one process and wrong for a suite that moves YVSAI_HOME
        # under it
        goals._cache.clear()
        self.addCleanup(goals._cache.clear)
        from yvsai.store import db as dbmod

        self.addCleanup(setattr, dbmod, "_db", dbmod._db)
        dbmod._db = None
        self.scope = "project/one"

    def _restore(self):
        import os

        if self.prev is None:
            os.environ.pop("YVSAI_HOME", None)
        else:
            os.environ["YVSAI_HOME"] = self.prev


class SettingAndReading(_Store):
    def test_nothing_is_set_to_begin_with(self):
        self.assertIsNone(self.g.current(self.scope))

    def test_what_you_set_comes_back(self):
        self.g.set_goal(self.scope, "fix the ask modal", by="user")
        goal = self.g.current(self.scope)
        self.assertEqual(goal.text, "fix the ask modal")
        self.assertEqual(goal.by, "user")

    def test_it_survives_a_new_process(self):
        # The whole point: /new clears the conversation, and tomorrow
        # is a new process. Neither is a reason to forget what you are
        # doing.
        self.g.set_goal(self.scope, "fix the ask modal", by="user")
        self.g._cache.clear()
        self.assertEqual(self.g.current(self.scope).text, "fix the ask modal")

    def test_projects_do_not_share_one(self):
        self.g.set_goal(self.scope, "fix the ask modal", by="user")
        self.g.set_goal("project/two", "port the parser", by="user")
        self.assertEqual(self.g.current(self.scope).text, "fix the ask modal")
        self.assertEqual(self.g.current("project/two").text, "port the parser")

    def test_an_empty_goal_is_not_a_goal(self):
        self.assertIsNone(self.g.set_goal(self.scope, "   ", by="user"))
        self.assertIsNone(self.g.current(self.scope))


class EveryChangeSaysWhatItReplaced(_Store):
    def test_the_previous_text_is_kept(self):
        self.g.set_goal(self.scope, "fix the ask modal", by="user")
        self.g.set_goal(self.scope, "fix the modal only", by="model")
        goal = self.g.current(self.scope)
        self.assertEqual(goal.was, "fix the ask modal")
        self.assertEqual(goal.by, "model")

    def test_undo_puts_it_back(self):
        self.g.set_goal(self.scope, "fix the ask modal", by="user")
        self.g.set_goal(self.scope, "fix the modal only", by="model")
        self.g.undo(self.scope)
        self.assertEqual(self.g.current(self.scope).text, "fix the ask modal")

    def test_undo_with_nothing_to_undo_is_quiet(self):
        self.assertIsNone(self.g.undo(self.scope))


class OnlyYouRemoveOne(_Store):
    """The model may say a goal is finished."""

    def test_clearing_leaves_nothing_set(self):
        self.g.set_goal(self.scope, "fix the ask modal", by="user")
        self.g.clear(self.scope)
        self.assertIsNone(self.g.current(self.scope))

    def test_marking_done_needs_evidence(self):
        self.g.set_goal(self.scope, "fix the ask modal", by="user")
        out = self.g.mark_done(self.scope, evidence="")
        self.assertIsInstance(out, str)
        self.assertIn("evidence", out)
        self.assertIsNotNone(self.g.current(self.scope))

    def test_marking_done_with_evidence_closes_it(self):
        self.g.set_goal(self.scope, "fix the ask modal", by="user")
        self.assertIsNone(
            self.g.mark_done(self.scope, evidence="make check green at 1873")
        )
        self.assertIsNone(self.g.current(self.scope))

    def test_a_finished_goal_is_kept_and_readable(self):
        self.g.set_goal(self.scope, "fix the ask modal", by="user")
        self.g.mark_done(self.scope, evidence="make check green at 1873")
        last = self.g.last_done(self.scope)
        self.assertEqual(last.text, "fix the ask modal")
        self.assertIn("1873", last.evidence)

    def test_marking_done_with_no_goal_says_so(self):
        self.assertIsInstance(self.g.mark_done(self.scope, evidence="x"), str)


class ANamedCheckHasToHaveRun(unittest.TestCase):
    """`evidence` was required and never examined."""

    def setUp(self):
        here = str(Path(__file__).resolve().parent)
        if here not in sys.path:
            sys.path.insert(0, here)
        from test_goal_done_tool import _ToolHome

        self.h = _ToolHome("run")
        self.h.setUp()
        self.addCleanup(self.h.doCleanups)

    def test_done_is_refused_when_the_check_fails(self):
        self.h.set("run: ls /no-such-dir-here")
        out = self.h.done("trust me it's fine")
        self.assertTrue(out.startswith("error"), out)
        self.assertIsNotNone(self.h.g.current(self.h.scope))

    def test_and_accepted_once_it_passes(self):
        self.h.set("run: ls -d /")
        self.assertIn("verified", self.h.done("green"))
        self.assertIsNone(self.h.g.current(self.h.scope))

    def test_a_goal_naming_no_check_is_never_waved_through(self):
        """Nothing was checked, so it is a claim the user settles, not a pass."""
        self.h.g.set_goal(
            self.h.scope, "talk to the user about naming", by="user"
        )
        self.assertIn("claimed", self.h.done("they agreed"))
        self.assertEqual(self.h.g.review(self.h.scope)["state"], "claimed")

    def test_the_refusal_says_what_would_settle_it(self):
        self.h.set("run: ls /no-such-dir-here")
        out = self.h.done("x")
        self.assertIn("exited 2", out)
        self.assertIn("mark it done again", out)


class ItWearsItsAge(_Store):
    """The one failure mode of a goal that outlives its conversation."""

    def test_today_shows_no_age_at_all(self):
        # Absence is the signal, the same rule as a healthy machine
        # showing no temperature mark.
        self.g.set_goal(self.scope, "fix the ask modal", by="user")
        self.assertEqual(self.g.age_label(self.g.current(self.scope)), "")

    def test_older_than_today_says_how_old(self):
        import time

        self.g.set_goal(self.scope, "fix the ask modal", by="user")
        goal = self.g.current(self.scope)
        goal.at = time.time() - 3 * 86400
        self.assertIn("3 days", self.g.age_label(goal))

    def test_one_day_is_not_pluralised(self):
        import time

        self.g.set_goal(self.scope, "fix the ask modal", by="user")
        goal = self.g.current(self.scope)
        goal.at = time.time() - 86400 * 1.2
        self.assertIn("1 day", self.g.age_label(goal))
        self.assertNotIn("days", self.g.age_label(goal))


class TheBlockItPutsInThePrompt(_Store):
    def test_an_open_goal_is_in_the_prompt(self):
        self.g.set_goal(self.scope, "fix the ask modal", by="user")
        self.assertIn("fix the ask modal", self.g.block(self.scope))

    def test_no_goal_is_no_block(self):
        self.assertEqual(self.g.block(self.scope), "")

    def test_a_finished_goal_is_no_block_either(self):
        # It stops telling the model what to work on the moment it is
        # done.
        self.g.set_goal(self.scope, "fix the ask modal", by="user")
        self.g.mark_done(self.scope, evidence="green")
        self.assertEqual(self.g.block(self.scope), "")

    def test_the_block_says_it_is_the_users_goal(self):
        self.g.set_goal(self.scope, "fix the ask modal", by="user")
        self.assertIn("goal", self.g.block(self.scope).lower())


if __name__ == "__main__":
    unittest.main()


class TheTool(_Store):
    """What the model may do to a goal, and what it may not."""

    def tool(self):
        from yvsai.tools.goal import GoalTool

        t = GoalTool()
        t.scope_hook = staticmethod(lambda: self.scope)
        from yvsai.tools.goal import GoalTool as G

        G.scope_hook = staticmethod(lambda: self.scope)
        self.addCleanup(setattr, G, "scope_hook", None)
        return t

    # The frame the model must bring with any aim it sets. These three
    # tests set one, so they carry it.
    FRAME = {
        "route": "read the modal, then the binding",
        "proof": "escape closes it and the composer survives",
        "checks": "make test",
    }

    def test_it_sets_one(self):
        out = self.tool().run(goal="fix the ask modal", **self.FRAME)
        self.assertNotIn("error", out)
        self.assertEqual(self.g.current(self.scope).text, "fix the ask modal")
        self.assertEqual(self.g.current(self.scope).by, "model")

    def test_setting_over_one_says_what_it_replaced(self):
        self.g.set_goal(self.scope, "fix the ask modal", by="user")
        out = self.tool().run(goal="fix the modal only", **self.FRAME)
        self.assertIn("fix the ask modal", out)

    def test_reading_it_back_changes_nothing(self):
        self.g.set_goal(self.scope, "fix the ask modal", by="user")
        out = self.tool().run()
        self.assertIn("fix the ask modal", out)
        self.assertEqual(self.g.current(self.scope).by, "user")

    def test_it_cannot_clear_one(self):
        # The rule with teeth: there is no parameter for it, and asking
        # in the obvious way is answered with the command that does it.
        self.g.set_goal(self.scope, "fix the ask modal", by="user")
        out = self.tool().run(goal="")
        self.assertIsNotNone(self.g.current(self.scope))
        self.assertIn("/goal clear", out)

    def test_done_without_evidence_is_refused(self):
        self.g.set_goal(self.scope, "fix the ask modal", by="user")
        out = self.tool().run(done=True)
        self.assertIn("evidence", out)
        self.assertIsNotNone(self.g.current(self.scope))

    def test_done_with_evidence_finishes_it(self):
        self.g.set_goal(self.scope, "fix the ask modal", by="user")
        out = self.tool().run(done=True, evidence="make check green at 1873")
        self.assertNotIn("error", out)
        self.assertIsNone(self.g.current(self.scope))
        self.assertIn("1873", self.g.last_done(self.scope).evidence)

    def test_every_result_repeats_that_it_cannot_clear(self):
        # Guidance where the model is already thinking about the goal,
        # rather than only in a description read on every request and
        # attended to on none.
        self.g.set_goal(self.scope, "fix the ask modal", by="user")
        for out in (
            self.tool().run(),
            self.tool().run(goal="something else", **self.FRAME),
        ):
            self.assertIn("/goal clear", out)


class TheInjections(_Store):
    """Four places the rule fires, because one is not enough."""

    def test_a_turn_that_ends_with_the_goal_open(self):
        from yvsai.store.goals import open_goal_note

        note = open_goal_note("fix the ask modal")
        self.assertIn("fix the ask modal", note)
        self.assertTrue(note.strip().startswith("<system_note_"))
        self.assertIn("not finished", note.lower())

    def test_no_goal_means_no_note(self):
        from yvsai.store.goals import open_goal_note

        self.assertEqual(open_goal_note(""), "")

    def test_claiming_it_is_finished(self):
        from yvsai.store.goals import claims_finished

        for said in (
            "All done — the suite is green.",
            "That's everything, finished.",
            "Complete. Nothing else to do.",
        ):
            with self.subTest(said=said):
                self.assertTrue(claims_finished(said))

    def test_ordinary_prose_is_not_a_claim(self):
        from yvsai.store.goals import claims_finished

        for said in (
            "I fixed the width bug in theme.py.",
            "Here is what I found.",
            "The test finished in 68s.",
        ):
            with self.subTest(said=said):
                self.assertFalse(claims_finished(said))

    def test_the_finished_note_asks_for_evidence(self):
        from yvsai.store.goals import finished_note

        note = finished_note("fix the ask modal")
        self.assertIn("fix the ask modal", note)
        self.assertIn("evidence", note.lower())
        self.assertTrue(note.strip().startswith("<system_note_"))

    def test_every_note_says_how_to_ignore_it(self):
        from yvsai.store.goals import finished_note, open_goal_note

        for note in (finished_note("x"), open_goal_note("x")):
            low = note.lower()
            self.assertTrue(
                "if" in low, "a note that cannot be wrong cannot be ignored"
            )


class TheGoalIsScopedToTheSession(_Store):
    """A goal follows the session that set it, not the project."""

    def test_the_same_session_keeps_its_goal(self):
        from yvsai.store.goals import session_scope

        s1 = session_scope(7)
        self.g.set_goal(s1, "fix the ask modal", by="user")
        self.assertEqual(self.g.current(s1).text, "fix the ask modal")

    def test_a_different_session_does_not_see_it(self):
        from yvsai.store.goals import session_scope

        s1 = session_scope(7)
        s2 = session_scope(8)
        self.g.set_goal(s1, "fix the ask modal", by="user")
        self.assertIsNone(self.g.current(s2))

    def test_a_restarted_session_keeps_its_goal(self):
        # /resume reuses the same session id, so the goal survives
        # restart.
        from yvsai.store.goals import session_scope

        s = session_scope(7)
        self.g.set_goal(s, "fix the ask modal", by="user")
        self.assertEqual(
            self.g.current(session_scope(7)).text, "fix the ask modal"
        )

    def test_a_new_session_starts_clean(self):
        from yvsai.store.goals import session_scope

        self.g.set_goal(session_scope(7), "fix the ask modal", by="user")
        self.assertIsNone(self.g.current(session_scope(9)))


class TwoTerminalsDoNotEraseEachOther(_Store):
    """goals.json is one file for every session on the machine, loaded once
    into a module cache and written back WHOLE."""

    def test_another_sessions_goal_survives_my_save(self):
        import json

        self.g.set_goal("session:1", "mine", by="user")
        # The other terminal writes its own scope into the same file.
        path = self.g._file()
        raw = json.loads(path.read_text())
        raw["session:2"] = {
            "open": {"text": "theirs", "by": "user"},
            "done": [],
        }
        path.write_text(json.dumps(raw))
        # And I save again, from my stale cache.
        self.g.set_goal("session:1", "mine, revised", by="user")
        raw = json.loads(path.read_text())
        self.assertIn("session:2", raw)
        self.assertEqual(raw["session:2"]["open"]["text"], "theirs")
        self.assertEqual(raw["session:1"]["open"]["text"], "mine, revised")


class AChildKeysOnItsAgentNotTheSharedBucket(_Store):
    """A child process never writes a sessions-table row so `_session_id` stays
    None and `session_scope(None)` collapses to the single literal key
    'session/new'."""

    def _child(self, agent_id):
        from yvsai.core import agents
        from yvsai.core.session import Session

        self.addCleanup(agents.set_self, None)
        agents.set_self(agents.Spec(id=agent_id, goal="g", depth=1))
        s = Session()
        s._is_child = True
        return s

    def test_a_child_does_not_read_the_shared_bucket(self):
        self.g.set_goal("session/new", "somebody else's stale goal")
        s = self._child("abc")
        self.assertNotEqual(s._goal_scope(), "session/new")
        self.assertEqual(self.g.block(s._goal_scope()), "")

    def test_the_child_key_is_its_agent_id(self):
        from yvsai.store.goals import agent_scope

        s = self._child("abc")
        self.assertEqual(s._goal_scope(), agent_scope("abc"))

    def test_two_children_do_not_share_a_goal(self):
        a = self._child("aaa")._goal_scope()
        b = self._child("bbb")._goal_scope()
        self.assertNotEqual(a, b)

    def test_a_terminal_still_keys_on_its_session(self):
        from yvsai.core.session import Session
        from yvsai.store.goals import session_scope

        s = Session()
        s._session_id = 42
        self.assertEqual(s._goal_scope(), session_scope(42))


class ATerminalBeforeItsFirstMessage(_Store):
    """`_session_id` is None until the first message writes the row, and
    `session_scope(None)` collapsed to the one literal key 'session/new' for a
    TERMINAL as well as for a child."""

    def _terminal(self, uuid):
        from yvsai.core.session import Session

        s = Session()
        s._session_uuid = uuid
        return s

    def test_two_fresh_terminals_do_not_share_a_key(self):
        a, b = self._terminal("aaa"), self._terminal("bbb")
        self.assertNotEqual(a._goal_scope(), "session/new")
        self.assertNotEqual(a._goal_scope(), b._goal_scope())

    def test_a_goal_set_at_boot_is_not_in_the_next_terminal(self):
        a = self._terminal("aaa")
        self.g.set_goal(a._goal_scope(), "this session's aim")
        b = self._terminal("bbb")
        self.assertEqual(self.g.block(b._goal_scope()), "")

    def test_the_first_message_carries_the_goal_into_the_row(self):
        from yvsai.core.client import Message

        a = self._terminal("aaa")
        before = a._goal_scope()
        self.g.set_goal(before, "this session's aim")
        a._remember_turn(Message("user", "hello"))
        self.assertIsNotNone(a._session_id)
        after = a._goal_scope()
        self.assertNotEqual(after, before)
        self.assertEqual(self.g.current(after).text, "this session's aim")
        # Moved, not copied: one place it can be marked done.
        self.assertIsNone(self.g.current(before))

    def test_a_boot_goal_from_a_session_that_never_spoke_is_offered(self):
        """A goal typed and then abandoned before a message is still a user's
        goal, so the next terminal in the project is offered it the way any
        other session's is."""
        import os

        os.environ["YVSAI_SCOPE"] = "github.com/x/y"
        self.addCleanup(os.environ.pop, "YVSAI_SCOPE", None)
        a = self._terminal("aaa")
        self.g.set_goal(a._goal_scope(), "abandoned at boot")
        found = self.g.carry_over("session/2")
        self.assertIsNotNone(found)
        self.assertEqual(found[1].text, "abandoned at boot")
