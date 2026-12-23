"""What the screen shows after a rewind, as against after a compaction."""

from __future__ import annotations

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from yvsai.core.client import Message
from yvsai.store.db import Database


class _Session(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = Database(Path(self.tmp.name) / "t.db")
        self.sid = self.db.new_session()
        for i, (role, body) in enumerate(
            [
                ("user", "first question"),
                ("assistant", "first answer"),
                ("user", "second question"),
                ("assistant", "second answer"),
            ]
        ):
            self.db.add_message(self.sid, i, role, body)

    def bodies(self, rows):
        return [str(r["content"]) for r in rows]


class ACompactionStaysOnScreen(_Session):
    def test_the_model_loses_the_turns(self):
        self.db.rewrite_history(self.sid, [Message("user", "a summary")])
        self.assertEqual(
            self.bodies(self.db.load_messages(self.sid)), ["a summary"]
        )

    def test_but_the_screen_can_still_scroll_to_them(self):
        """The behaviour full_record was written for, and it must not change: a
        summary where an afternoon of work had been."""
        self.db.rewrite_history(self.sid, [Message("user", "a summary")])
        shown = self.bodies(self.db.full_record(self.sid))
        self.assertIn("first question", shown)
        self.assertIn("second answer", shown)


class ARewindDoesNot(_Session):
    def test_the_model_loses_the_turns_too(self):
        keep = [
            Message("user", "first question"),
            Message("assistant", "first answer"),
        ]
        self.db.rewrite_history(self.sid, keep, reason="rewind")
        self.assertEqual(
            self.bodies(self.db.load_messages(self.sid)),
            ["first question", "first answer"],
        )

    def test_and_the_screen_does_not_show_the_discarded_branch(self):
        """The bug."""
        keep = [
            Message("user", "first question"),
            Message("assistant", "first answer"),
        ]
        self.db.rewrite_history(self.sid, keep, reason="rewind")
        shown = self.bodies(self.db.full_record(self.sid))
        self.assertNotIn("second question", shown)
        self.assertNotIn("second answer", shown)

    def test_what_was_kept_is_still_on_screen(self):
        keep = [
            Message("user", "first question"),
            Message("assistant", "first answer"),
        ]
        self.db.rewrite_history(self.sid, keep, reason="rewind")
        shown = self.bodies(self.db.full_record(self.sid))
        self.assertIn("first question", shown)

    def test_a_compaction_before_the_rewind_still_scrolls(self):
        """Rewinding must not hide turns that a compaction had merely
        summarised."""
        self.db.rewrite_history(self.sid, [Message("user", "a summary")])
        self.db.rewrite_history(
            self.sid, [Message("user", "a summary")], reason="rewind"
        )
        shown = self.bodies(self.db.full_record(self.sid))
        self.assertIn("first question", shown)


class TheDefaultIsUnchanged(_Session):
    """Every row already on disk was written by a compaction, and there are
    tens of thousands of them."""

    def test_no_reason_means_compaction(self):
        self.db.rewrite_history(self.sid, [Message("user", "s")])
        self.assertIn(
            "first question", self.bodies(self.db.full_record(self.sid))
        )

    def test_an_unknown_reason_is_treated_as_a_compaction(self):
        """Fail towards keeping things visible."""
        self.db.rewrite_history(self.sid, [Message("user", "s")], reason="wat")
        self.assertIn(
            "first question", self.bodies(self.db.full_record(self.sid))
        )

    def test_the_replay_harness_can_still_see_everything(self):
        keep = [Message("user", "first question")]
        self.db.rewrite_history(self.sid, keep, reason="rewind")
        rows = self.db.load_messages(self.sid, include_superseded=True)
        self.assertIn("second answer", self.bodies(rows))
