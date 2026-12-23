"""A subdirectory's own instructions file, surfaced when it is touched."""

from __future__ import annotations

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.core import projectdoc  # noqa: E402


class _Repo(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.top = Path(self.tmp.name).resolve()
        subprocess.run(
            ["git", "init", "-q"],
            cwd=str(self.top),
            check=True,
            capture_output=True,
        )
        (self.top / "CLAUDE.md").write_text("# Root\nrepo-wide rules\n")
        self.pkg = self.top / "packages" / "x"
        self.pkg.mkdir(parents=True)
        (self.pkg / "AGENTS.md").write_text("# Package x\nlocal rules\n")

    def nested(self, touched: str):
        return projectdoc.nested_above(self.top / touched, self.top)


class TheNearestFileAboveAPath(_Repo):
    def test_a_file_in_the_package_finds_the_package_doc(self):
        self.assertEqual(
            self.nested("packages/x/service.py"), self.pkg / "AGENTS.md"
        )

    def test_a_file_directly_under_the_top_finds_nothing(self):
        # The root file is in the prefix already; nothing nested is
        # above a top-level file.
        self.assertIsNone(self.nested("main.py"))

    def test_it_never_returns_the_root_file(self):
        got = self.nested("packages/x/service.py")
        self.assertNotEqual(got, self.top / "CLAUDE.md")

    def test_the_nearest_one_wins(self):
        deep = self.pkg / "sub"
        deep.mkdir()
        (deep / "AGENTS.md").write_text("# deeper\n")
        self.assertEqual(
            self.nested("packages/x/sub/f.py"), deep / "AGENTS.md"
        )

    def test_a_vendored_tree_is_skipped(self):
        nm = self.top / "node_modules" / "dep"
        nm.mkdir(parents=True)
        (nm / "AGENTS.md").write_text("# a dependency's own file\n")
        self.assertIsNone(self.nested("node_modules/dep/index.js"))

    def test_a_path_outside_the_top_finds_nothing(self):
        self.assertIsNone(
            projectdoc.nested_above(Path("/etc/hosts"), self.top)
        )


class TheNote(_Repo):
    def test_it_names_the_file_and_its_directory(self):
        note = projectdoc.nested_note([self.pkg / "AGENTS.md"], self.top)
        self.assertIn("AGENTS.md", note)
        self.assertIn("packages/x", note)

    def test_it_states_position_not_government(self):
        note = projectdoc.nested_note(
            [self.pkg / "AGENTS.md"], self.top
        ).lower()
        self.assertIn("may", note)
        # It does not assert the file governs the code.
        self.assertNotIn("you must follow", note)

    def test_empty_is_no_note(self):
        self.assertEqual(projectdoc.nested_note([], self.top), "")

    def test_it_is_one_harness_note(self):
        from yvsai.core import provenance as P

        note = projectdoc.nested_note([self.pkg / "AGENTS.md"], self.top)
        self.assertEqual(len(P.NOTE_OPEN.findall(note)), 1)
        self.assertTrue(P.is_harness_text(note))

    def test_two_files_are_named_in_one_note(self):
        b = self.top / "packages" / "y"
        b.mkdir()
        (b / "CLAUDE.md").write_text("# y\n")
        note = projectdoc.nested_note(
            [self.pkg / "AGENTS.md", b / "CLAUDE.md"], self.top
        )
        self.assertIn("packages/x", note)
        self.assertIn("packages/y", note)


class TheSessionAnnouncesEachOnce(_Repo):
    """The announce-once and cheap-gate logic lives in the session method,
    keyed on the shared read/write ledger."""

    def setUp(self):
        super().setUp()
        import os
        import tempfile as _tf

        os.environ.setdefault("YVSAI_HOME", _tf.mkdtemp())
        from yvsai.tools.builtin import state as file_state

        self.state = file_state
        self._before = dict(file_state.seen)
        self.addCleanup(self._restore_state)

        from yvsai.core.session import Session

        self.s = Session()
        # Skip the git fork: pin the toplevel the session would find.
        self.s._project_top = self.top
        self.s._project_top_done = True

    def _restore_state(self):
        self.state.seen.clear()
        self.state.seen.update(self._before)

    def touch(self, rel: str):
        # record() only stamps a file that exists (it reads
        # mtime/size).
        f = self.pkg / rel
        f.write_text("x = 1\n")
        self.state.record(f)

    def test_the_first_touch_under_a_package_names_its_file(self):
        self.touch("service.py")
        note = self.s._nested_docs_note()
        self.assertIn("packages/x", note)
        self.assertIn("AGENTS.md", note)

    def test_a_second_file_in_the_same_package_is_silent(self):
        self.touch("service.py")
        self.s._nested_docs_note()
        self.touch("other.py")
        self.assertEqual(self.s._nested_docs_note(), "")

    def test_a_path_examined_once_is_not_rewalked(self):
        self.touch("service.py")
        self.s._nested_docs_note()
        self.assertEqual(self.s._nested_docs_note(), "")


class ItIsWiredIntoTheRoundBoundary(unittest.TestCase):
    def test_send_calls_the_nested_note(self):
        import inspect

        from yvsai import app

        self.assertIn("_nested_docs_note", inspect.getsource(app.Repl._send))


if __name__ == "__main__":
    unittest.main()
