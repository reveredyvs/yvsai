"""The model proposing a skill, and you deciding."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.store import skills  # noqa: E402


class Drafting(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ix = skills.SkillIndex(Path(self.tmp.name))

    def _draft(
        self, name="deploy", desc="How to ship the bot.", body="1. push"
    ):
        return self.ix.draft(name, desc, body)

    def test_a_draft_is_written(self):
        p = self._draft()
        self.assertTrue(p.exists())
        self.assertIn("How to ship the bot.", p.read_text())

    def test_it_does_not_land_in_the_index(self):
        """The whole point: nothing the model wrote reaches its own prompt."""
        self._draft()
        self.ix.refresh(force=True)
        self.assertNotIn("deploy", self.ix.skills)
        self.assertNotIn("deploy", self.ix.index_block())

    def test_drafts_are_listed_separately(self):
        self._draft()
        self.assertEqual([d.name for d in self.ix.drafts()], ["deploy"])

    def test_accepting_moves_it_into_the_index(self):
        self._draft()
        self.ix.accept("deploy")
        self.ix.refresh(force=True)
        self.assertIn("deploy", self.ix.skills)

    def test_accepting_leaves_no_draft_behind(self):
        self._draft()
        self.ix.accept("deploy")
        self.assertEqual(self.ix.drafts(), [])

    def test_rejecting_removes_it(self):
        self._draft()
        self.ix.reject("deploy")
        self.assertEqual(self.ix.drafts(), [])
        self.ix.refresh(force=True)
        self.assertNotIn("deploy", self.ix.skills)

    def test_accepting_something_that_is_not_drafted_is_an_error(self):
        with self.assertRaises(KeyError):
            self.ix.accept("never-drafted")

    def test_a_draft_cannot_overwrite_a_live_skill(self):
        self.ix.create("deploy", "The one you approved.")
        with self.assertRaises(FileExistsError):
            self._draft()

    def test_the_name_is_a_slug_not_a_path(self):
        for bad in ("../escape", "/etc/passwd", ""):
            with self.subTest(name=bad):
                with self.assertRaises(ValueError):
                    self.ix.draft(bad, "d", "b")

    def test_the_draft_directory_is_not_scanned_as_a_skill(self):
        self._draft()
        self.ix.refresh(force=True)
        self.assertEqual(self.ix.skills, {})


class TheToolAnnouncesItself(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        from tests import sandbox_home

        sandbox_home(self, self.tmp.name)

    def test_it_is_registered_so_the_model_can_see_it(self):
        from yvsai.tools.builtin import BUILTIN_TOOLS

        self.assertIn("skill_draft", {t.name for t in BUILTIN_TOOLS})

    def test_it_is_not_dangerous_because_it_cannot_take_effect(self):
        from yvsai.tools.skill_tools import SkillDraft

        self.assertFalse(SkillDraft.dangerous)

    def test_the_result_tells_the_model_it_is_not_live(self):
        from yvsai.tools.skill_tools import SkillDraft

        out = SkillDraft().run(
            name="deploy", description="How to ship.", body="1. push"
        )
        self.assertIn("not active", out.lower())
        self.assertIn("/skills accept", out)

    def test_a_write_is_announced(self):
        from yvsai.tools.skill_tools import SkillDraft

        seen = []
        SkillDraft.on_draft = staticmethod(lambda *a: seen.append(a))
        self.addCleanup(setattr, SkillDraft, "on_draft", None)
        SkillDraft().run(name="deploy", description="d", body="b")
        self.assertEqual(len(seen), 1)


if __name__ == "__main__":
    unittest.main()
