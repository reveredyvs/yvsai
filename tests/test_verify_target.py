"""The verify-after-edit note names the test module nearest the change."""

from __future__ import annotations

import os
import shutil
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("YVSAI_HOME", tempfile.mkdtemp())

from yvsai.core import harness  # noqa: E402
from yvsai.store.vectors import VecHit  # noqa: E402


class _Repo(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="yvsai-vt-"))
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        (self.root / "src" / "pkg").mkdir(parents=True)
        (self.root / "tests").mkdir()
        self.write(
            "src/pkg/fetching.py",
            '"""Where a fetch may go: the gate on the address."""\n',
        )
        self.write(
            "tests/test_fetch_gate.py",
            '"""The fetch gate refuses private addresses."""\n'
            "from pkg import fetching\n",
        )
        self.write(
            "tests/test_readable.py",
            '"""Bytes to markdown: the extractor and the strip."""\n'
            "from pkg import readable\n",
        )
        self.write(
            "tests/test_web_search.py",
            '"""The search reader and the wall it stands behind."""\n'
            "from pkg import searching\n",
        )

    def write(self, rel, text):
        p = self.root / rel
        p.write_text(text)
        return p


class ExactMatchesNeedNoVector(_Repo):
    def test_a_test_that_imports_the_module_is_named(self):
        got = harness.nearest_tests(
            [str(self.root / "src/pkg/fetching.py")], self.root / "tests"
        )
        self.assertEqual(got, ["tests/test_fetch_gate.py"])

    def test_nothing_names_nothing(self):
        got = harness.nearest_tests(
            [str(self.root / "src/pkg/nothing.py")], self.root / "tests"
        )
        self.assertEqual(got, [])

    def test_docstrings_are_the_corpus(self):
        texts = harness.test_docstrings(self.root / "tests")
        self.assertEqual(
            texts["tests/test_fetch_gate.py"],
            "The fetch gate refuses private addresses.",
        )
        self.assertEqual(len(texts), 3)


class TheVectorOrdersAndBackfills(_Repo):
    def test_the_vector_breaks_a_tie_between_two_importers(self):
        self.write(
            "tests/test_fetch_pages.py",
            '"""A long page is paged, not refused."""\nfrom pkg import fetching\n',
        )

        def rank(ns, qvec, limit=10):
            return [
                VecHit("tests/test_fetch_pages.py", 0.7),
                VecHit("tests/test_fetch_gate.py", 0.4),
            ]

        got = harness.nearest_tests(
            [str(self.root / "src/pkg/fetching.py")],
            self.root / "tests",
            rank=rank,
            qvec=[1.0],
        )
        self.assertEqual(
            got, ["tests/test_fetch_pages.py", "tests/test_fetch_gate.py"]
        )

    def test_a_docstring_match_above_the_floor_backfills(self):
        def rank(ns, qvec, limit=10):
            return [
                VecHit("tests/test_web_search.py", 0.55),
                VecHit("tests/test_readable.py", 0.20),
            ]

        got = harness.nearest_tests(
            [str(self.root / "src/pkg/fetching.py")],
            self.root / "tests",
            rank=rank,
            qvec=[1.0],
        )
        self.assertEqual(
            got, ["tests/test_fetch_gate.py", "tests/test_web_search.py"]
        )


class TheNoteNamesIt(unittest.TestCase):
    def test_the_nearest_module_is_in_the_note(self):
        note = harness.verify_after_edit_note(
            True, ("edit_file",), nearest="tests/test_fetch_gate.py"
        )
        self.assertIn("tests/test_fetch_gate.py", note)
        self.assertIn("nearest this change", note)
        self.assertLess(len(harness.provenance.unharness(note)), 300)

    def test_a_known_check_still_wins(self):
        note = harness.verify_after_edit_note(
            True,
            ("edit_file",),
            checks="make test",
            nearest="tests/test_fetch_gate.py",
        )
        self.assertIn("make test", note)
        self.assertNotIn("nearest this change", note)

    def test_without_a_nearest_the_old_note_stands(self):
        self.assertEqual(
            harness.verify_after_edit_note(True, ("edit_file",)),
            harness.VERIFY_AFTER_EDIT_NOTE,
        )

    def test_the_turn_loop_hands_the_gate_the_nearest(self):
        import inspect

        from yvsai.core.session import Session

        src = inspect.getsource(Session._send)
        self.assertIn("nearest=self._nearest_test(", src)
        body = inspect.getsource(Session._nearest_test)
        self.assertIn("nearest_tests(", body)
        self.assertIn('want("tests"', body)

    def test_turn_end_carries_the_nearest(self):
        t = harness.TurnEnd(
            text="done",
            edited_code=True,
            turn_tools=("edit_file",),
            nearest="tests/test_x.py",
        )
        nudge = harness.turn_end_nudge(t)
        self.assertEqual(nudge.kind, "verify")
        self.assertIn("tests/test_x.py", nudge.note)


if __name__ == "__main__":
    unittest.main()
