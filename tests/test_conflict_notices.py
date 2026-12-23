"""Read→edit notices: an agent that read a file is told when another edits it."""

from __future__ import annotations

import importlib
import os
import tempfile
import unittest
from pathlib import Path


class _Tree(unittest.TestCase):
    def setUp(self):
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
        from yvsai.core import agents

        importlib.reload(agents)
        self.a = agents
        self.root = agents.create(goal="root", depth=0)
        self.A = agents.create(
            goal="A", parent=self.root.id, depth=1, name="alpha"
        )
        self.B = agents.create(
            goal="B", parent=self.root.id, depth=1, name="beta"
        )
        self.C = agents.create(goal="C", parent=self.root.id, depth=1)
        # A real file under the cwd, so the scope check keeps it.
        self.cwd = self.tmp.name
        self.f = str(Path(self.cwd) / "shared.py")
        Path(self.f).write_text("x = 1\n")

    def _read(self, who, path=None):
        self.a.note_reads_under(who.id, [path or self.f], self.cwd)


class ASiblingLearnsItsCopyWentStale(_Tree):
    def test_a_reader_is_notified_when_a_sibling_writes(self):
        self._read(self.A)
        self.a.note_write(self.B.id, self.f)
        notes = self.a.take_notices(self.A.id)
        self.assertTrue(notes, "the reader got no notice")
        self.assertIn("beta", notes[0])  # names the sibling by name
        self.assertIn("shared.py", notes[0])

    def test_the_writer_is_not_notified_about_its_own_write(self):
        self._read(self.B)
        self.a.note_write(self.B.id, self.f)
        self.assertEqual(self.a.take_notices(self.B.id), [])

    def test_an_agent_that_never_read_it_gets_nothing(self):
        self._read(self.A)
        self.a.note_write(self.B.id, self.f)
        self.assertEqual(self.a.take_notices(self.C.id), [])

    def test_the_parent_editing_is_worded_as_the_parent(self):
        # C read it; the parent (root) writes it. The wording says
        # "parent".
        self._read(self.C)
        self.a.note_write(self.root.id, self.f)
        notes = self.a.take_notices(self.C.id)
        self.assertTrue(notes)
        self.assertIn("parent", notes[0].lower())


class ItIsCoalescedAndScoped(_Tree):
    def test_five_edits_before_a_reread_are_one_notice(self):
        self._read(self.A)
        for _ in range(5):
            self.a.note_write(self.B.id, self.f)
        self.assertEqual(len(self.a.take_notices(self.A.id)), 1)

    def test_a_reread_rearms_the_notice(self):
        self._read(self.A)
        self.a.note_write(self.B.id, self.f)
        self.assertEqual(len(self.a.take_notices(self.A.id)), 1)
        # A reads again, B edits again → a fresh notice.
        self._read(self.A)
        self.a.note_write(self.B.id, self.f)
        self.assertEqual(len(self.a.take_notices(self.A.id)), 1)

    def test_a_read_outside_the_cwd_is_not_tracked(self):
        outside = str(Path(self.tmp.name).parent / "elsewhere.py")
        self.a.note_reads_under(self.A.id, [outside], self.cwd)
        self.a.note_write(self.B.id, outside)
        self.assertEqual(self.a.take_notices(self.A.id), [])

    def test_notices_drain_once(self):
        self._read(self.A)
        self.a.note_write(self.B.id, self.f)
        self.assertTrue(self.a.take_notices(self.A.id))
        self.assertEqual(self.a.take_notices(self.A.id), [])


if __name__ == "__main__":
    unittest.main()
