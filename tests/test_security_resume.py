"""`/resume` hands the next conversation none of the review's delivery."""

from __future__ import annotations

import threading
import unittest

from tests.test_security_deliver import VULN, Rig, high, text
from yvsai.core.security import deliver


def _saved(words: str = "the conversation to open") -> int:
    from yvsai.store.db import db

    d = db()
    sid = d.new_session("", {})
    d.add_message(sid, 0, "user", words, None, None, None)
    d.add_message(sid, 1, "assistant", "hi", None, None, None)
    d.set_title(sid, words)
    return sid


def _resume(rig: Rig, arg: str) -> None:
    from yvsai.commands.session import cmd_resume

    # The terminal's replay of the record; the headless rig has no screen
    # to draw it on.
    rig.sess._replay = lambda *a, **k: None
    cmd_resume(rig.sess, arg)


class AResumedConversationIsToldNothingOfTheLast(unittest.TestCase):
    def test_a_note_owed_to_the_last_is_not_the_next_ones(self):
        rig = Rig(self)
        rig.sess._security_told.add("shell=True")
        rig.sess._security_wakes = 2
        deliver._owe_note(rig.sess, deliver.note(_open_finding()))
        target = _saved()
        _resume(rig, f"#{target}")
        self.assertEqual(rig.sess._session_id, target, "it did not resume")
        self.assertIsNone(rig.sess._security_owed)
        self.assertEqual(rig.sess._security_told, set())
        self.assertEqual(rig.sess._security_wakes, 0)
        # Nothing for a wake to carry, so the terminal's check submits
        # none; and the next turn's tail holds no security note.
        deliver.submit_wake(rig.sess)
        self.assertNotIn(deliver.WAKE, rig.sess.submitted)
        rig.turn("carry on", text("ok"))
        last = str(rig.turn_requests()[-1]["messages"])
        self.assertNotIn("security_review", last)
        self.assertNotIn("S1", last)

    def test_a_review_still_running_for_the_last_owes_the_next_nothing(self):
        rig = Rig(self, hosted=True)
        rig.hold = threading.Event()
        self.addCleanup(rig.hold.set)
        rig.reviews.append(text(high()))
        rig.turn("add it", rig.write("app.py", VULN), text("done"))
        self.assertTrue(rig.held.wait(5))
        _resume(rig, f"#{_saved()}")
        rig.hold.set()
        self.assertTrue(rig.settle())
        self.assertEqual([f.id for f in rig.store.findings()], ["S1"])
        self.assertIsNone(rig.sess._security_owed)
        self.assertEqual(rig.sess.submitted, [])
        self.assertIn("in /security", rig.review_text())

    def test_a_resume_refused_keeps_the_conversation_and_its_note(self):
        rig = Rig(self)
        deliver._owe_note(rig.sess, "owed to this one")
        here = rig.sess._session_id
        _resume(rig, "#999999")
        self.assertEqual(rig.sess._session_id, here)
        self.assertEqual(rig.sess._security_owed, "owed to this one")


def _open_finding():
    from yvsai.core.security.findings import Finding

    return [
        Finding(
            id="S1",
            severity="high",
            file="app.py",
            line=2,
            title="a shell built from the request",
            why="the argument reaches the shell",
            fix="pass a list and no shell",
            source="review",
        )
    ]


if __name__ == "__main__":
    unittest.main()
