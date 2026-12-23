"""Proving you have seen a file, by more than one route."""

from __future__ import annotations

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from yvsai.tools import builtin
from yvsai.tools.permissions import approvals, files_read


class _Files(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        builtin.state.seen.clear()
        self.addCleanup(builtin.state.seen.clear)

    def file(self, name="f.txt", body="alpha\nbeta\ngamma\n"):
        p = self.dir / name
        p.write_text(body)
        return p


class AnExactMatchStandsInForAReadStamp(_Files):
    def test_editing_an_unread_file_works_when_the_text_matches(self):
        p = self.file()
        out = builtin.EditFile().run(
            path=str(p), old_string="beta", new_string="BETA"
        )
        self.assertNotIn("not read", out)
        self.assertIn("BETA", p.read_text())

    def test_a_text_that_does_not_match_still_fails_on_the_match(self):
        """Reporting "you have not read this" about a file whose contents the
        model got wrong sends it to re-read instead of to look at what it
        typed."""
        p = self.file()
        out = builtin.EditFile().run(
            path=str(p), old_string="not in the file", new_string="x"
        )
        self.assertNotIn("not read", out)

    def test_a_successful_edit_records_the_file(self):
        p = self.file()
        builtin.EditFile().run(
            path=str(p), old_string="beta", new_string="BETA"
        )
        self.assertIn(str(p), builtin.state.seen)

    def test_writing_a_whole_unread_file_is_still_refused(self):
        """A full overwrite proves nothing about what it replaces, which is the
        case the guard was written for."""
        p = self.file()
        out = builtin.WriteFile().run(path=str(p), content="everything new")
        self.assertIn("not read", out)
        self.assertEqual(p.read_text(), "alpha\nbeta\ngamma\n")

    def test_a_file_that_changed_since_the_read_is_still_refused(self):
        """The match proves the region is intact, not that the rest of the file
        is what the model last saw."""
        p = self.file()
        builtin.state.record(p)
        p.write_text("alpha\nbeta\ngamma\nsomeone else was here\n")
        out = builtin.EditFile().run(
            path=str(p), old_string="beta", new_string="BETA"
        )
        self.assertIn("changed on disk", out)

    def test_a_file_that_does_not_exist_is_still_refused(self):
        out = builtin.EditFile().run(
            path=str(self.dir / "nope.txt"), old_string="a", new_string="b"
        )
        self.assertNotIn("BETA", out)
        self.assertTrue("exist" in out or "error" in out.lower())


class TheDescriptionsSayWhichGuardIsWhich(_Files):
    """The prose was wrong in both directions at once."""

    def setUp(self):
        super().setUp()
        self.p = self.file()

    def test_edit_does_not_require_a_read_and_no_longer_claims_to(self):
        from yvsai.tools.builtin import EditFile

        self.assertIsNone(
            builtin.state.check(self.p, proven=True),
            "an exact match stands in for a read stamp",
        )
        self.assertNotIn("read the file first", EditFile.description.lower())

    def test_and_says_what_it_does_check(self):
        """Staleness still applies: a match proves the region is intact, not
        that the rest of the file is what was last seen."""
        from yvsai.tools.builtin import EditFile

        self.assertIn("changed", EditFile.description.lower())

    def test_write_refuses_an_unread_file_and_now_says_so(self):
        from yvsai.tools.builtin import WriteFile

        self.assertIsNotNone(builtin.state.check(self.p))
        self.assertIn("read", WriteFile.description.lower())

    def test_and_that_its_own_writes_count_as_reading(self):
        from yvsai.tools.builtin import WriteFile

        self.assertIn("append", WriteFile.description.lower())


class WhatCountsAsReadingWithBash(unittest.TestCase):
    """Every shape it does not recognise costs one extra read_file; every shape
    it wrongly credits costs somebody their file."""

    def test_cat_reads_the_file(self):
        self.assertEqual(files_read("cat notes.md"), ["notes.md"])

    def test_cat_with_several_files_reads_all_of_them(self):
        self.assertEqual(files_read("cat a.py b.py"), ["a.py", "b.py"])

    def test_flags_are_not_files(self):
        self.assertEqual(files_read("cat -n a.py"), ["a.py"])

    def test_nl_and_bat_count_too(self):
        self.assertEqual(files_read("nl a.py"), ["a.py"])
        self.assertEqual(files_read("bat a.py"), ["a.py"])

    def test_head_does_not_count(self):
        """The whole point."""
        self.assertEqual(files_read("head -5 a.py"), [])

    def test_tail_does_not_count(self):
        self.assertEqual(files_read("tail -20 a.py"), [])

    def test_a_ranged_sed_does_not_count(self):
        self.assertEqual(files_read("sed -n '1,40p' a.py"), [])

    def test_a_pipeline_that_could_truncate_does_not_count(self):
        """`cat a.py | head -5` prints five lines."""
        self.assertEqual(files_read("cat a.py | head -5"), [])

    def test_a_redirect_does_not_count(self):
        """`cat a.py > b.py` shows nothing at all, and is a write."""
        self.assertEqual(files_read("cat a.py > b.py"), [])

    def test_a_command_substitution_does_not_count(self):
        self.assertEqual(files_read("cat $(ls *.py)"), [])

    def test_a_variable_path_does_not_count(self):
        self.assertEqual(files_read("cat $FILE"), [])

    def test_grep_does_not_count(self):
        self.assertEqual(files_read("grep -n def a.py"), [])

    def test_an_empty_or_odd_command_yields_nothing(self):
        for cmd in ("", "   ", "cat", "ls"):
            self.assertEqual(files_read(cmd), [], cmd)

    def test_it_reads_past_a_leading_cd(self):
        """`cd x && cat y` is how a model writes half its commands."""
        self.assertEqual(files_read("cd src && cat a.py"), ["a.py"])


class ReadingWithBashThenWriting(_Files):
    """The reported symptom, end to end through the real tool."""

    def setUp(self):
        super().setUp()
        # There is no interactive session to approve a command, and
        # this is about what a *successful* read records
        approvals.session_yolo = True
        self.addCleanup(setattr, approvals, "session_yolo", False)

    def test_cat_then_write_is_allowed(self):
        p = self.file()
        builtin.Command().run(command=f"cat {p}")
        out = builtin.WriteFile().run(path=str(p), content="new contents\n")
        self.assertNotIn("not read", out)
        self.assertEqual(p.read_text(), "new contents\n")

    def test_head_then_write_is_still_refused(self):
        p = self.file()
        builtin.Command().run(command=f"head -1 {p}")
        out = builtin.WriteFile().run(path=str(p), content="new contents\n")
        self.assertIn("not read", out)

    def test_a_failed_cat_records_nothing(self):
        missing = self.dir / "nope.txt"
        builtin.Command().run(command=f"cat {missing}")
        self.assertEqual(builtin.state.seen, {})

    def test_a_file_too_large_to_show_whole_records_nothing(self):
        """Output over the spill limit is excerpted at the dispatch seam, so
        the model is handed part of it and a path to the rest."""
        from yvsai.core.overflow import LIMIT

        p = self.file(body="x" * (LIMIT + 1000))
        builtin.Command().run(command=f"cat {p}")
        self.assertEqual(builtin.state.seen, {})

    def test_the_stamp_is_the_one_from_after_the_command(self):
        """Recording a stale stamp would make the next write fail as 'changed
        on disk'."""
        p = self.file()
        builtin.Command().run(command=f"cat {p}")
        self.assertIsNone(builtin.state.check(p))
