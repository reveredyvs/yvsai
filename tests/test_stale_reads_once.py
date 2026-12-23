"""The stale-read notice fires once per change, and a deleted file retires."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as NS

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))


class StaleOnce(unittest.TestCase):
    def setUp(self):
        from yvsai.tools.builtin import state

        self.state = state
        self.keep = dict(state.seen)
        state.seen.clear()
        self.addCleanup(self._restore)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.changed = Path(self.tmp.name) / "a.py"
        self.gone = Path(self.tmp.name) / "b.py"
        for p in (self.changed, self.gone):
            p.write_text("one\n")
            state.record(p)
        self.changed.write_text("one\ntwo\n")
        self.gone.unlink()

    def _restore(self):
        self.state.seen.clear()
        self.state.seen.update(self.keep)

    def test_reported_once_and_the_deleted_one_is_named_as_such(self):
        from yvsai.core.session import Session

        changed, gone = Session._stale_reads(NS())
        self.assertEqual(changed, [str(self.changed)])
        self.assertEqual(gone, [str(self.gone)])
        self.assertEqual(Session._stale_reads(NS()), ([], []))
        self.assertNotIn(str(self.changed), self.state.seen)
        self.assertNotIn(str(self.gone), self.state.seen)

    def test_the_note_says_deleted_and_not_read_it_again(self):
        from yvsai.core import harness as H

        note = H.stale_reads_note([], gone=["src/b.py"])
        self.assertIn("deleted", note)
        self.assertIn("src/b.py", note)
        self.assertNotIn("Read them again", note)
        both = H.stale_reads_note(["src/a.py"], gone=["src/b.py"])
        self.assertIn("src/a.py", both)
        self.assertIn("deleted", both)


if __name__ == "__main__":
    unittest.main()
