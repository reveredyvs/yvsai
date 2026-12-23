"""The turns a compaction folded are still searchable, and a rewind's are not."""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))


class _Home(unittest.TestCase):
    def setUp(self):
        import importlib

        from yvsai import paths

        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        prev = os.environ.get("YVSAI_HOME")
        os.environ["YVSAI_HOME"] = self.tmp.name
        self.addCleanup(
            lambda: (
                os.environ.__setitem__("YVSAI_HOME", prev)
                if prev
                else os.environ.pop("YVSAI_HOME", None)
            )
        )
        importlib.reload(paths)
        from yvsai.store import db as db_mod

        importlib.reload(db_mod)
        self.db = db_mod
        d = db_mod.db()
        self.sid = d.new_session("m", {})
        d.add_message(self.sid, 0, "user", "why is the parser slow")
        d.add_message(
            self.sid, 1, "assistant", "because it recompiles the regex"
        )
        d.add_message(self.sid, 2, "user", "try the secret-branch idea")
        d.add_message(self.sid, 3, "assistant", "the walker is the fix")

    def _tool(self):
        from yvsai.tools.recall import SessionSearch

        return SessionSearch()

    def _fold(self, reason="compact"):
        from yvsai.core.client import Message

        self.db.db().rewrite_history(
            self.sid,
            [
                Message("user", "summary of the parser talk"),
                Message("assistant", "the walker is the fix"),
            ],
            reason=reason,
        )


class FoldedTurnsStaySearchable(_Home):
    def test_a_folded_row_is_found_and_marked(self):
        self._fold()
        out = self._tool().run(query="recompiles", session_id=self.sid)
        self.assertIn("recompiles the regex", out)
        self.assertIn("compacted away", out)

    @staticmethod
    def _line(out, text):
        return next(ln for ln in out.splitlines() if text in ln)

    def test_a_live_row_is_not_marked(self):
        self._fold()
        out = self._tool().run(query="summary of", session_id=self.sid)
        line = self._line(out, "summary of the parser talk")
        self.assertNotIn("compacted away", line)

    def test_the_kept_tail_appears_once_and_as_live(self):
        self._fold()
        out = self._tool().run(query="walker", session_id=self.sid)
        self.assertEqual(out.count("the walker is the fix"), 1)
        line = self._line(out, "the walker is the fix")
        self.assertNotIn("compacted away", line)

    def test_a_folded_opening_request_is_marked_as_folded(self):
        """The control for the two above: the frame line IS marked, so their
        line-level check is not passing on a mark nothing prints."""
        self._fold()
        out = self._tool().run(query="summary of", session_id=self.sid)
        line = self._line(out, "why is the parser slow")
        self.assertIn("compacted away", line)

    def test_a_rewound_row_never_surfaces(self):
        self._fold(reason="rewind")
        out = self._tool().run(query="secret-branch", session_id=self.sid)
        self.assertNotIn("try the secret-branch idea", out)
        self.assertIn("does not mention", out)

    def test_a_cross_session_hit_can_be_drilled_into(self):
        self._fold()
        listing = self._tool().run(query="recompiles")
        self.assertIn(f"#{self.sid}", listing)
        inside = self._tool().run(query="recompiles", session_id=self.sid)
        self.assertNotIn("does not mention", inside)


if __name__ == "__main__":
    unittest.main()
