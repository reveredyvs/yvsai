"""Telling the model it may write to AGENTS.md, and what not to do there."""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

os.environ.setdefault("YVSAI_HOME", tempfile.mkdtemp())

from yvsai.core import projectdoc  # noqa: E402

DOC = """# yvsai

## Layout
src/ is the tree.

## Style
Wrapped by hand.
"""


class _InADir(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.d = Path(self.tmp.name).resolve()
        self.was = Path.cwd()
        self.addCleanup(os.chdir, self.was)
        os.chdir(self.d)
        projectdoc.refresh()
        self.addCleanup(projectdoc.refresh)

    def doc(self, text: str = DOC, name: str = "AGENTS.md") -> Path:
        p = self.d / name
        p.write_text(text)
        return p


class WhenItFires(_InADir):
    def test_a_green_check_the_file_does_not_name(self):
        self.doc()
        self.assertTrue(projectdoc.update_note("make test"))

    def test_it_names_the_command(self):
        self.doc()
        self.assertIn("make test", projectdoc.update_note("make test"))

    def test_it_names_the_file(self):
        self.doc()
        self.assertIn("AGENTS.md", projectdoc.update_note("make test"))

    def test_it_works_for_the_other_name_too(self):
        self.doc(name="CLAUDE.md")
        self.assertIn("CLAUDE.md", projectdoc.update_note("make test"))


class WhenItStaysQuiet(_InADir):
    def test_the_file_already_names_the_check(self):
        self.doc(DOC + "\n## Tests\n`make test` runs them.\n")
        self.assertEqual(projectdoc.update_note("make test"), "")

    def test_the_file_names_it_in_a_different_case(self):
        """A heading spelled `Make Test` is the same fact."""
        self.doc(DOC + "\nRun MAKE TEST before pushing.\n")
        self.assertEqual(projectdoc.update_note("make test"), "")

    def test_there_is_no_check_to_report(self):
        self.doc()
        self.assertEqual(projectdoc.update_note(""), "")

    def test_there_is_no_project_file_at_all(self):
        """Creating one is `/init`, which a user types."""
        self.assertEqual(projectdoc.update_note("make test"), "")

    def test_an_unreadable_file_is_not_an_opportunity(self):
        p = self.doc()
        p.write_bytes(b"")
        self.assertEqual(projectdoc.update_note("make test"), "")


class WhatItSays(_InADir):
    def note(self) -> str:
        self.doc()
        return projectdoc.update_note("make test")

    def test_it_is_marked_as_the_program_speaking(self):
        self.assertTrue(self.note().lstrip().startswith("<system_note_"))

    def test_it_closes_the_bracket_it_opened(self):
        self.assertTrue(self.note().rstrip().endswith(">"))

    def test_it_says_to_add_rather_than_rewrite(self):
        self.assertIn("append", self.note().lower())

    def test_it_says_whose_file_it_is(self):
        self.assertIn("author", self.note().lower())

    def test_it_says_what_the_cost_of_leaving_it_is(self):
        """A note that only issues an instruction gets obeyed once and tuned
        out."""
        self.assertIn("session", self.note().lower())

    def test_it_leaves_a_way_out(self):
        """Every nudge here can be declined in words."""
        self.assertIn("one-off", self.note().lower())

    def test_it_does_not_promise_the_write_is_unapproved(self):
        """`write_file` asks, unless the user turned that off."""
        low = self.note().lower()
        self.assertNotIn("no approval", low)
        self.assertNotIn("without asking", low)


class WhereItLands(unittest.TestCase):
    def test_the_turn_loop_asks_for_it(self):
        import inspect

        from yvsai.core.session import Session

        src = inspect.getsource(Session._send)
        self.assertIn("_projectdoc_note", src)

    def test_it_is_offered_once_a_session(self):
        """Repeating it every round would be the same sentence about the same
        file until the model stopped reading the brackets."""
        import inspect

        from yvsai.core.session import Session

        src = inspect.getsource(Session._projectdoc_note)
        self.assertIn("_nudged_projectdoc", src)


class ItIsNotAPrefixBlock(_InADir):
    def test_the_prefix_line_says_nothing_about_updating(self):
        """The invitation rides a tool result, where nothing before it moves."""
        self.doc()
        self.assertNotIn("append", projectdoc.env_line().lower())


class TheOneShotSurvivesARedRun(unittest.TestCase):
    """Red, then green, is the ordinary shape of the work here."""

    def session(self):
        from yvsai.core.session import Session

        return Session()

    def check(self, value: str):
        from yvsai.core import session as sess

        was = sess.known_check
        self.addCleanup(setattr, sess, "known_check", was)
        sess.known_check = lambda *a, **k: value

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.d = Path(self.tmp.name).resolve()
        self.was = Path.cwd()
        self.addCleanup(os.chdir, self.was)
        os.chdir(self.d)
        (self.d / "AGENTS.md").write_text(DOC)
        projectdoc.refresh()
        self.addCleanup(projectdoc.refresh)

    def test_a_failing_test_run_does_not_spend_it(self):
        self.check("")
        s = self.session()
        self.assertEqual(s._projectdoc_note(["make test"]), "")
        self.assertFalse(s._nudged_projectdoc)

    def test_and_the_green_run_after_it_still_fires(self):
        self.check("")
        s = self.session()
        s._projectdoc_note(["make test"])
        self.check("make test")
        self.assertIn("make test", s._projectdoc_note(["make test"]))
        self.assertTrue(s._nudged_projectdoc)

    def test_a_round_that_ran_no_test_never_reads_the_ledger(self):
        """The regex is the cheap half of the gate and it is asked first:
        `known_check` reads a file, and this runs on every round of every turn.
        """
        asked = []
        from yvsai.core import session as sess

        was = sess.known_check
        self.addCleanup(setattr, sess, "known_check", was)
        sess.known_check = lambda *a, **k: asked.append(1) or "make test"
        s = self.session()
        self.assertEqual(s._projectdoc_note(["ls -la"]), "")
        self.assertEqual(asked, [])
        self.assertFalse(s._nudged_projectdoc)

    def test_it_says_it_once(self):
        self.check("make test")
        s = self.session()
        self.assertTrue(s._projectdoc_note(["make test"]))
        self.assertEqual(s._projectdoc_note(["make test"]), "")

    def test_a_file_that_already_names_the_check_spends_it(self):
        """Nothing to say and nothing that will change: the file names the
        command, so re-reading it every green run is a file read per turn for
        an answer that is already known."""
        (self.d / "AGENTS.md").write_text(DOC + "\nRun `make test`.\n")
        self.check("make test")
        s = self.session()
        self.assertEqual(s._projectdoc_note(["make test"]), "")
        self.assertTrue(s._nudged_projectdoc)


if __name__ == "__main__":
    unittest.main()
