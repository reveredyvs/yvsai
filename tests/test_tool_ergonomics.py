from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.tools.builtin import Command, EditFile, Grep  # noqa: E402


class GrepShowsWhatIsAround(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        Path(self.d, "a.py").write_text(
            "line one\nline two\nNEEDLE here\nline four\nline five\n"
        )

    def test_no_context_by_default(self):
        out = Grep().run(pattern="NEEDLE", path=self.d)
        self.assertIn("NEEDLE", out)
        self.assertNotIn("line two", out)

    def test_context_brings_the_neighbours(self):
        out = Grep().run(pattern="NEEDLE", path=self.d, context=1)
        self.assertIn("line two", out)
        self.assertIn("line four", out)

    def test_more_context_reaches_further(self):
        out = Grep().run(pattern="NEEDLE", path=self.d, context=2)
        self.assertIn("line one", out)
        self.assertIn("line five", out)

    def test_a_silly_number_is_clamped_not_obeyed(self):
        # A model asking for 500 lines of context is asking for the
        # file.
        out = Grep().run(pattern="NEEDLE", path=self.d, context=9999)
        self.assertLess(len(out.splitlines()), 60)

    def test_it_is_described(self):
        props = Grep().parameters["properties"]
        self.assertIn("context", props)
        self.assertTrue(props["context"]["description"])


class EditFileTakesABatch(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.p = Path(self.d, "x.py")
        self.p.write_text("alpha\nbeta\ngamma\n")
        from yvsai.tools import builtin

        # The read-before-write guard: pretend we read it.
        builtin.state.record(self.p)

    def test_the_single_form_still_works(self):
        EditFile().run(path=str(self.p), old_string="alpha", new_string="A")
        self.assertIn("A\nbeta", self.p.read_text())

    def test_several_edits_in_one_call(self):
        out = EditFile().run(
            path=str(self.p),
            edits=[
                {"old": "alpha", "new": "A"},
                {"old": "gamma", "new": "G"},
            ],
        )
        self.assertNotIn("error", out.lower())
        text = self.p.read_text()
        self.assertIn("A", text)
        self.assertIn("G", text)

    def test_they_apply_in_order(self):
        from yvsai.tools import builtin

        self.p.write_text("one\n")
        builtin.state.record(self.p)
        EditFile().run(
            path=str(self.p),
            edits=[
                {"old": "one", "new": "two"},
                {"old": "two", "new": "three"},
            ],
        )
        self.assertEqual(self.p.read_text().strip(), "three")

    def test_a_missing_string_fails_the_whole_batch(self):
        # Atomic: half an edit is a file in a state nobody designed.
        before = self.p.read_text()
        out = EditFile().run(
            path=str(self.p),
            edits=[
                {"old": "alpha", "new": "A"},
                {"old": "not-present", "new": "X"},
            ],
        )
        self.assertIn("error", out.lower())
        self.assertEqual(self.p.read_text(), before)

    def test_it_says_which_edit_failed(self):
        out = EditFile().run(
            path=str(self.p),
            edits=[{"old": "alpha", "new": "A"}, {"old": "nope", "new": "X"}],
        )
        self.assertIn("2", out)

    def test_the_count_is_reported(self):
        out = EditFile().run(
            path=str(self.p),
            edits=[
                {"old": "alpha", "new": "A"},
                {"old": "beta", "new": "B"},
            ],
        )
        self.assertIn("2", out)


class BashCanBeToldWhere(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        Path(self.d, "marker.txt").write_text("here")
        Command._running = None
        self.addCleanup(setattr, Command, "_running", None)
        self.c = Command()
        self.c.approval_hook = lambda *a, **k: "once"

    def test_it_runs_where_it_is_told(self):
        out = self.c.run(command="ls", cwd=self.d, timeout=20)
        self.assertIn("marker.txt", out)

    def test_without_it_nothing_changes(self):
        out = self.c.run(command="pwd", timeout=20)
        self.assertIn(os.getcwd(), out)

    def test_a_directory_that_is_not_one_says_so(self):
        out = self.c.run(command="ls", cwd="/no/such/place", timeout=20)
        self.assertIn("error", out.lower())

    def test_it_is_described(self):
        props = Command().parameters["properties"]
        self.assertIn("cwd", props)
        self.assertTrue(props["cwd"]["description"])


if __name__ == "__main__":
    unittest.main()
