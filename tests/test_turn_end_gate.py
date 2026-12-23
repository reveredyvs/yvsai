from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.core.harness import TurnEnd, turn_end_nudge  # noqa: E402


def turn(**kw) -> TurnEnd:
    base = dict(
        text="",
        goal=None,
        wrote_any=False,
        edited_code=False,
        turn_calls=0,
        turn_bash=(),
        turn_tools=(),
        searched=False,
        fetched=False,
        spent=frozenset(),
        finish="",
    )
    base.update(kw)
    return TurnEnd(**base)


DONE = "All done — the fix is in."
EDIT_NO_CHECK = dict(edited_code=True, wrote_any=True, turn_tools=())
COMMITTED = dict(
    edited_code=True, wrote_any=True, turn_bash=('git commit -m "x"',)
)


class AQuietTurnIsLeftAlone(unittest.TestCase):
    def test_nothing_earned_says_nothing(self):
        self.assertIsNone(turn_end_nudge(turn()))

    def test_an_ordinary_answer_with_no_edit_says_nothing(self):
        self.assertIsNone(turn_end_nudge(turn(text="here is the answer")))


class EachOneFiresOnItsOwnTurn(unittest.TestCase):
    def test_an_unchecked_edit_gets_the_verify_nudge(self):
        got = turn_end_nudge(turn(**EDIT_NO_CHECK))
        self.assertIsNotNone(got)
        self.assertEqual(got.kind, "verify")

    def test_an_unchecked_commit_gets_the_commit_nudge(self):
        got = turn_end_nudge(turn(**COMMITTED))
        self.assertEqual(got.kind, "commit")

    def test_a_search_with_no_fetch_gets_the_research_nudge(self):
        got = turn_end_nudge(turn(searched=True))
        self.assertEqual(got.kind, "research")

    def test_a_signoff_with_no_goal_gets_the_no_goal_nudge(self):
        got = turn_end_nudge(turn(text=DONE, wrote_any=True, turn_calls=4))
        self.assertEqual(got.kind, "nogoal")

    def test_every_note_it_returns_is_a_real_note(self):
        for t in (
            turn(**EDIT_NO_CHECK),
            turn(**COMMITTED),
            turn(searched=True),
            turn(text=DONE, wrote_any=True, turn_calls=4),
        ):
            got = turn_end_nudge(t)
            self.assertTrue(got.note.strip(), got.kind)
            self.assertTrue(got.note.strip().startswith("<system_note_"))


class OnlyOneSpeaksPerRound(unittest.TestCase):
    def test_the_no_goal_chain_outranks_the_rest(self):
        # A turn that signed off AND edited without checking earns two.
        got = turn_end_nudge(turn(text=DONE, turn_calls=4, **EDIT_NO_CHECK))
        self.assertEqual(got.kind, "nogoal")

    def test_a_commit_outranks_a_bare_edit(self):
        # They cannot both hold and the shared slot is what says so.
        got = turn_end_nudge(turn(text="", **COMMITTED))
        self.assertEqual(got.kind, "commit")

    def test_and_research_outranks_nothing_it_should_not(self):
        got = turn_end_nudge(turn(searched=True, **EDIT_NO_CHECK))
        self.assertEqual(got.kind, "verify")


class EachSpeaksAtMostOncePerTurn(unittest.TestCase):
    def test_a_spent_slot_stays_quiet(self):
        t = turn(spent=frozenset({"verify"}), **EDIT_NO_CHECK)
        self.assertIsNone(turn_end_nudge(t))

    def test_commit_and_verify_share_one(self):
        t = turn(spent=frozenset({"verify"}), **COMMITTED)
        self.assertIsNone(turn_end_nudge(t))

    def test_but_research_has_its_own(self):
        t = turn(spent=frozenset({"verify"}), searched=True)
        self.assertEqual(turn_end_nudge(t).kind, "research")


class TheGoalChainSilencesTheOthersAndNotTheReverse(unittest.TestCase):
    """Once the goal chain has spoken this turn the later three stay quiet; a
    goal note is never blocked by an earlier verify, because each is its own
    concern."""

    def test_a_spent_no_goal_silences_verify(self):
        t = turn(spent=frozenset({"nogoal"}), **EDIT_NO_CHECK)
        self.assertIsNone(turn_end_nudge(t))

    def test_and_silences_research(self):
        t = turn(spent=frozenset({"nogoal"}), searched=True)
        self.assertIsNone(turn_end_nudge(t))

    def test_but_a_spent_verify_does_not_silence_the_no_goal_nudge(self):
        t = turn(
            spent=frozenset({"verify"}),
            text=DONE,
            wrote_any=True,
            turn_calls=4,
        )
        self.assertEqual(turn_end_nudge(t).kind, "nogoal")


class ASettingSilencesItsOwnAndNothingElse(unittest.TestCase):
    def test_verify_off(self):
        t = turn(**EDIT_NO_CHECK)
        self.assertIsNone(turn_end_nudge(t, enabled={"verify_nudge": False}))

    def test_and_leaves_research_alone(self):
        t = turn(searched=True)
        got = turn_end_nudge(t, enabled={"verify_nudge": False})
        self.assertEqual(got.kind, "research")

    def test_an_unknown_setting_name_changes_nothing(self):
        got = turn_end_nudge(
            turn(**EDIT_NO_CHECK), enabled={"nonsense": False}
        )
        self.assertEqual(got.kind, "verify")


class TheTablesAgreeWithEachOther(unittest.TestCase):
    """Four tables carry this decision and a name in one that is missing from
    another is a rule nobody wrote and nobody can see."""

    def tables(self):
        from yvsai.core import harness as H

        return H._ORDER, H._SLOT, H._SWITCH, H._SILENCED_BY

    def test_no_kind_appears_twice_in_the_order(self):
        order, *_ = self.tables()
        self.assertEqual(len(order), len(set(order)))

    def test_every_kind_in_the_order_has_a_slot(self):
        order, slot, *_ = self.tables()
        self.assertEqual(set(order), set(slot))

    def test_every_switch_names_a_kind_that_exists(self):
        order, _slot, switch, _sil = self.tables()
        self.assertEqual(set(switch) - set(order), set())

    def test_and_every_silencer_does_too(self):
        order, _slot, _switch, silenced = self.tables()
        self.assertEqual(set(silenced) - set(order), set())

    def test_the_goal_nudge_is_the_one_with_no_switch(self):
        order, _slot, switch, _sil = self.tables()
        self.assertEqual(set(order) - set(switch), {"goal"})

    def test_slot_for_is_the_one_spelling_of_the_pairing(self):
        from yvsai.core import harness as H

        self.assertEqual(H.slot_for("commit"), H.slot_for("verify"))
        self.assertNotEqual(H.slot_for("goal"), H.slot_for("nogoal"))


class ACutReplyGetsNoNudge(unittest.TestCase):
    """A turn whose last round hit the output cap is not a finished turn."""

    def test_a_length_cut_silences_the_gate(self):
        t = turn(text=DONE, turn_calls=4, finish="length", **EDIT_NO_CHECK)
        self.assertIsNone(turn_end_nudge(t))

    def test_an_ordinary_finish_still_nudges(self):
        # The control: the guard fires on the cut, not on everything.
        t = turn(text=DONE, turn_calls=4, finish="stop", **EDIT_NO_CHECK)
        self.assertIsNotNone(turn_end_nudge(t))


class TheNoGoalNudgeNeedsWhatItAlwaysNeeded(unittest.TestCase):
    """Controls."""

    def test_a_one_call_fix_is_not_asked_for_proof(self):
        t = turn(text=DONE, wrote_any=True, turn_calls=1)
        self.assertIsNone(turn_end_nudge(t))

    def test_nor_a_done_reply_that_changed_nothing(self):
        t = turn(text=DONE, wrote_any=False, turn_calls=4)
        self.assertIsNone(turn_end_nudge(t))

    def test_nor_a_reply_that_does_not_sign_off(self):
        t = turn(text="next I will read it", wrote_any=True, turn_calls=4)
        self.assertIsNone(turn_end_nudge(t))
