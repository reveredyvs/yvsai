"""The trailer is paid where it buys something, and not everywhere."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.core import provenance as P  # noqa: E402
from yvsai.core.compaction import est_tokens  # noqa: E402


def NOTE(body: str, kind: str = "test") -> str:
    """A real note, minted the way every builder now mints one."""
    return P.system_note(body, kind=kind)


BARE = NOTE("eight rounds in — is this still the thing to be doing?")
WITH = NOTE("background job 1 `make test` finished, exit 1. Log: /l")
OUT = "FAILED (failures=3)"


class APayloadEarnsTheLongForm(unittest.TestCase):
    def test_a_note_with_something_under_it_keeps_the_full_trailer(self):
        out = P.stamp_notes(f"{WITH}\n{OUT}")
        self.assertIn(P.INTERNAL, out)

    def test_the_payload_itself_stays_outside_the_bracket(self):
        out = P.stamp_notes(f"{WITH}\n{OUT}")
        self.assertTrue(out.rstrip().endswith(OUT))


class ANudgeGetsTheShortOne(unittest.TestCase):
    def test_a_bare_note_does_not_pay_for_the_quoting_rule(self):
        out = P.stamp_notes(BARE)
        self.assertNotIn(P.INTERNAL, out)

    def test_it_gets_the_brief_trailer_instead(self):
        out = P.stamp_notes(BARE)
        self.assertIn(P.INTERNAL_BRIEF, out)

    def test_inside_the_container_like_the_other_one(self):
        out = P.stamp_notes(BARE)
        self.assertIn(P.INTERNAL_BRIEF + "</system_note_", out)

    def test_it_still_says_who_is_speaking(self):
        # The credibility clause is the one that reaches every note.
        low = P.INTERNAL_BRIEF.lower()
        self.assertIn("not from the user", low)

    def test_and_it_is_a_fraction_of_the_long_one(self):
        # The whole reason this exists. 79 tokens against about nine.
        self.assertLess(
            est_tokens(P.INTERNAL_BRIEF) * 4, est_tokens(P.INTERNAL)
        )


class SeveralNotesInOneMessageAreJudgedSeparately(unittest.TestCase):
    """`splice_tail` joins the turn's notes into one body, so the boundary
    between them is the thing most likely to be got wrong: the text after a
    bare note's bracket is the NEXT note, not a payload."""

    def test_two_bare_notes_are_both_brief(self):
        out = P.stamp_notes(f"{BARE}\n\n{BARE}")
        self.assertEqual(out.count(P.INTERNAL_BRIEF), 2)
        self.assertNotIn(P.INTERNAL, out)

    def test_a_bare_note_above_one_with_a_payload(self):
        out = P.stamp_notes(f"{BARE}\n\n{WITH}\n{OUT}")
        self.assertEqual(out.count(P.INTERNAL_BRIEF), 1)
        self.assertEqual(out.count(P.INTERNAL), 1)

    def test_and_a_payload_above_a_bare_note(self):
        out = P.stamp_notes(f"{WITH}\n{OUT}\n\n{BARE}")
        self.assertEqual(out.count(P.INTERNAL), 1)
        self.assertEqual(out.count(P.INTERNAL_BRIEF), 1)


class StampingIsStillIdempotent(unittest.TestCase):
    """`render.rebake_row` re-runs the boundary per resize, so a second pass
    must add nothing."""

    def test_a_bare_note_twice(self):
        once = P.stamp_notes(BARE)
        self.assertEqual(P.stamp_notes(once), once)

    def test_a_note_with_a_payload_twice(self):
        once = P.stamp_notes(f"{WITH}\n{OUT}")
        self.assertEqual(P.stamp_notes(once), once)

    def test_a_stamped_bare_note_never_collects_the_long_form(self):
        once = P.stamp_notes(BARE)
        self.assertNotIn(P.INTERNAL, P.stamp_notes(once))


class TheRealBuildersLandOnTheRightSide(unittest.TestCase):
    """Controls against the tree rather than against invented strings."""

    def test_a_finished_job_relays_its_output_in_an_envelope(self):
        from yvsai.core import harness as H

        note = H.job_notice(
            job_id=1,
            command="make test",
            exit=1,
            elapsed=61.0,
            log="/l",
            output="FAILED",
        )
        self.assertIn("<untrusted_data_", note)
        # The real wire door, `stamp_content` → `stamp_outside` →
        # `stamp_notes`
        self.assertIn(P.INTERNAL_BRIEF, P.stamp_content(note, "user"))
        self.assertIn("FAILED", note)

    def test_a_shell_note_relays_its_output(self):
        from yvsai.core import harness as H

        note = H.shell_note("ls", "", "a.py\nb.py", True)
        self.assertIn(P.INTERNAL, P.stamp_notes(note))

    def test_a_mid_turn_message_relays_the_persons_words(self):
        from yvsai.core import harness as H

        self.assertIn(P.INTERNAL, P.stamp_notes(H.interject_note("hi")))

    def test_a_cadence_nudge_does_not(self):
        from yvsai.core import harness as H

        note = H.progress_note(8, "make the transcript stop leaking", every=8)
        self.assertIn(P.INTERNAL_BRIEF, P.stamp_notes(note))
        self.assertNotIn(P.INTERNAL, P.stamp_notes(note))
