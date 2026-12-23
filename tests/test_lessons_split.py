"""The lessons split: prefs go to memory, the failure reflex stays."""

from __future__ import annotations

import shutil
import tempfile
import unittest
from pathlib import Path

from yvsai.store.lessons import (
    classify,
    looks_like_correction,
    looks_like_preference,
)
from yvsai.store.memory_pages import Memory
from yvsai.tools.pages_tools import PageWrite


class TheFailureReflexIsUntouched(unittest.TestCase):
    """The one half of lessons that survives."""

    def test_classify_still_recognises_a_failure(self):
        self.assertEqual(classify("command not found"), "no-such-program")

    def test_the_preference_detector_still_exists(self):
        self.assertTrue(looks_like_preference("always run make check first"))
        self.assertTrue(looks_like_correction("no, use read_file instead"))


class PrefsBecomeStagedProposals(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="yvsai-split-"))
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)
        self.mem = Memory(
            global_dir=self.dir / "g",
            project_dir=self.dir / "p",
            index_path=self.dir / "index.db",
            scope="proj",
        )
        self.addCleanup(self.mem.close)
        PageWrite.pending = []
        self.addCleanup(setattr, PageWrite, "pending", [])
        # The tests below describe the HELD path, which is what
        # stage_memory switches on; the default applies the capture.
        self._stage = PageWrite.stage
        PageWrite.stage = True
        self.addCleanup(setattr, PageWrite, "stage", self._stage)

        from yvsai import app as app_mod

        self.propose = app_mod.Repl.propose_rule_from_text.__get__(
            _Stub(self.mem)
        )

    def test_a_preference_is_staged_as_feedback(self):
        self.propose("always run make check before pushing", after="")
        self.assertEqual(len(PageWrite.pending), 1)
        self.assertEqual(PageWrite.pending[0]["kind"], "feedback")

    def test_a_plain_sentence_stages_nothing(self):
        self.propose("what time is it", after="")
        self.assertEqual(PageWrite.pending, [])

    def test_a_correction_records_what_it_followed(self):
        self.propose("no, use read_file instead", after="bash")
        self.assertTrue(PageWrite.pending)
        self.assertIn("bash", PageWrite.pending[0]["body"])


class CaptureAppliesByDefault(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="yvsai-cap-"))
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)
        self.mem = Memory(
            global_dir=self.dir / "g",
            project_dir=self.dir / "p",
            index_path=self.dir / "index.db",
            scope="proj",
        )
        self.addCleanup(self.mem.close)
        PageWrite.pending = []
        self.addCleanup(setattr, PageWrite, "pending", [])
        self._stage = PageWrite.stage
        PageWrite.stage = False
        self.addCleanup(setattr, PageWrite, "stage", self._stage)

        from yvsai import app as app_mod

        self.stub = _Stub(self.mem)
        self.propose = app_mod.Repl.propose_rule_from_text.__get__(self.stub)

    def test_a_preference_becomes_a_feedback_page_now(self):
        self.propose("always run make check before pushing", after="")
        self.assertEqual(PageWrite.pending, [])
        slug = self.stub._captured_slug
        page = self.mem.read(slug)
        self.assertIsNotNone(page)
        self.assertEqual(page.kind, "feedback")
        self.assertIn("make check", page.body)
        self.assertTrue(page.meta.get("description"))
        self.assertEqual(
            self.stub._pending_lessons, [(f"feedback: {slug}", False)]
        )
        self.assertTrue(
            any(m.startswith(f"{slug}@") for m in self.stub._memory_seen),
            self.stub._memory_seen,
        )

    def test_a_correction_records_what_it_followed(self):
        self.propose("no, use read_file instead", after="bash")
        page = self.mem.read(self.stub._captured_slug)
        self.assertIn("bash", page.body)

    def test_a_restatement_names_the_page_and_writes_nothing(self):
        # supersedes() would refuse the model's near-duplicate; a
        # capture must not overwrite a page somebody wrote in full with
        # one line.
        self.mem.write(
            "feedback",
            "durable",
            "always run make check before pushing\n\nBecause the hook…",
            name="make-check-first",
        )
        self.propose("always run make check before pushing", after="")
        self.assertEqual(self.stub._captured_slug, "make-check-first")
        self.assertTrue(self.stub._captured_restated)
        self.assertEqual(
            self.mem.read("make-check-first").body.splitlines()[-1],
            "Because the hook…",
        )

    def test_a_plain_sentence_captures_nothing(self):
        self.propose("what time is it", after="")
        self.assertEqual(self.stub._captured_slug, "")
        self.assertEqual(self.stub._pending_lessons, [])


class _Stub:
    # The real door the capture goes through, so the stub also proves what
    # it records
    from yvsai.core.session import Session as _Session

    _page_written = _Session._page_written

    def __init__(self, mem):
        self.pages_mem = mem
        self._scope = "proj"
        self._pending_lessons = []
        self._captured_slug = ""
        self._captured_restated = False
        self._memory_seen = set()
        self._retrieval_shown = set()

    def _announce_page_write(self, summary, staged):
        self._pending_lessons.append((summary, staged))


if __name__ == "__main__":
    unittest.main()


class AQuestionIsNotARule(unittest.TestCase):
    """A question asks; it lays down nothing, whatever words it uses to ask."""

    def test_a_question_with_never_in_it_is_not_a_preference(self):
        from yvsai.store.lessons import looks_like_preference

        self.assertFalse(
            looks_like_preference("why todo still open and never updated?")
        )
        self.assertFalse(
            looks_like_preference("do you always run make check?")
        )
        self.assertFalse(looks_like_preference("is that always the case"))

    def test_a_question_that_opens_like_a_correction_is_not_one(self):
        from yvsai.store.lessons import looks_like_correction

        self.assertFalse(
            looks_like_correction("don't you have a test for that?")
        )
        self.assertFalse(looks_like_correction("wrong file?"))

    def test_the_rules_still_land(self):
        from yvsai.store.lessons import (
            looks_like_correction,
            looks_like_preference,
        )

        self.assertTrue(looks_like_preference("never use rm -rf here"))
        self.assertTrue(looks_like_correction("don't use bash for reads"))
        self.assertTrue(looks_like_correction("do not touch theme.py"))
