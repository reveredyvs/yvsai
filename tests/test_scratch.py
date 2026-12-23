"""The scratchpad: a per-agent notes buffer that outlives compaction."""

from __future__ import annotations

import importlib
import os
import tempfile
import unittest


class _Home(unittest.TestCase):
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
        from yvsai.tools import scratch

        importlib.reload(scratch)
        self.a = agents
        self.s = scratch
        self.root = agents.create(goal="root", depth=0)
        # Put back, not left set.
        self.addCleanup(agents.set_self, agents.me())
        agents.set_self(self.root)


class WritingAndReading(_Home):
    def test_an_empty_pad_reads_as_empty(self):
        self.assertIn("empty", self.s.ScratchRead().run())

    def test_a_note_is_written_and_read_back(self):
        self.s.ScratchWrite().run(text="the api root needs /v1")
        self.assertIn("/v1", self.s.ScratchRead().run())

    def test_notes_append_rather_than_replace(self):
        self.s.ScratchWrite().run(text="first")
        self.s.ScratchWrite().run(text="second")
        out = self.s.ScratchRead().run()
        self.assertIn("first", out)
        self.assertIn("second", out)

    def test_clear_empties_it(self):
        self.s.ScratchWrite().run(text="something")
        self.s.ScratchClear().run()
        self.assertIn("empty", self.s.ScratchRead().run())

    def test_blank_write_is_refused(self):
        self.assertIn("error", self.s.ScratchWrite().run(text="   "))

    def test_it_survives_a_new_tool_instance(self):
        # The point: the note is a file, not instance state. A fresh
        # tool (a later turn, after compaction) still sees it.
        self.s.ScratchWrite().run(text="durable")
        self.assertIn("durable", self.s.ScratchRead().run())

    def test_a_full_pad_is_refused_not_truncated(self):
        big = "x" * (self.s.MAX_PAD + 10)
        out = self.s.ScratchWrite().run(text=big)
        self.assertIn("full", out.lower())


class EachAgentHasItsOwn(_Home):
    def test_a_child_pad_is_separate_from_the_parents(self):
        self.s.ScratchWrite().run(text="parent note")
        kid = self.a.create(goal="child", parent=self.root.id, depth=1)
        self.a.set_self(kid)
        # The child's pad starts empty
        self.assertIn("empty", self.s.ScratchRead().run())
        self.s.ScratchWrite().run(text="child note")
        # And back on the parent, the child's note is not there.
        self.a.set_self(self.root)
        out = self.s.ScratchRead().run()
        self.assertIn("parent note", out)
        self.assertNotIn("child note", out)


if __name__ == "__main__":
    unittest.main()
