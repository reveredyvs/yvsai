from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.store import skills  # noqa: E402


def _mk_skill(root: Path, name: str, body: str = "do the thing") -> None:
    d = root / name
    d.mkdir(parents=True)
    (d / "SKILL.md").write_text(
        f"---\nname: {name}\ndescription: {name} desc\n---\n\n{body}\n"
    )


class _Rig(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="yvsai-seed-"))
        self.src = self.tmp / "bundled"
        self.dest = self.tmp / "home-skills"
        self.src.mkdir()
        _mk_skill(self.src, "botforge")
        _mk_skill(self.src, "web-exploitation")
        # A stray file at the source root is not a skill and is
        # skipped.
        (self.src / "README.md").write_text("not a skill")
        self._no_seed = os.environ.pop("YVSAI_NO_SEED", None)

    def tearDown(self):
        if self._no_seed is not None:
            os.environ["YVSAI_NO_SEED"] = self._no_seed


class Seed(_Rig):
    def test_a_fresh_home_gets_every_bundled_skill(self):
        got = skills.seed(dest=self.dest, source=self.src)
        self.assertEqual(sorted(got), ["botforge", "web-exploitation"])
        self.assertTrue((self.dest / "botforge" / "SKILL.md").is_file())
        self.assertTrue(
            (self.dest / "web-exploitation" / "SKILL.md").is_file()
        )

    def test_a_reference_tree_comes_across_whole(self):
        (self.src / "botforge" / "references").mkdir()
        (self.src / "botforge" / "references" / "api.md").write_text("x")
        skills.seed(dest=self.dest, source=self.src)
        self.assertTrue(
            (self.dest / "botforge" / "references" / "api.md").is_file()
        )

    def test_an_existing_skill_is_left_untouched(self):
        _mk_skill(self.dest, "botforge", body="MY OWN EDIT")
        got = skills.seed(dest=self.dest, source=self.src)
        self.assertEqual(got, ["web-exploitation"])
        self.assertIn(
            "MY OWN EDIT", (self.dest / "botforge" / "SKILL.md").read_text()
        )

    def test_a_deleted_skill_is_not_resurrected_on_a_second_run(self):
        skills.seed(dest=self.dest, source=self.src)
        # The user removes one they do not want.
        import shutil

        shutil.rmtree(self.dest / "web-exploitation")
        # A skill that still exists is the marker the home is not fresh
        got = skills.seed(dest=self.dest, source=self.src)
        self.assertFalse((self.dest / "web-exploitation").exists())
        self.assertEqual(got, [])

    def test_the_test_suite_guard_is_honoured(self):
        os.environ["YVSAI_NO_SEED"] = "1"
        try:
            self.assertEqual(skills.seed(dest=self.dest, source=self.src), [])
        finally:
            os.environ.pop("YVSAI_NO_SEED", None)
        self.assertFalse(self.dest.exists() and any(self.dest.iterdir()))

    def test_a_stray_file_at_the_root_is_not_a_skill(self):
        skills.seed(dest=self.dest, source=self.src)
        self.assertFalse((self.dest / "README.md").exists())


class AnOldHomeGetsWhatItIsMissing(_Rig):
    def setUp(self):
        super().setUp()
        skills.seed(dest=self.dest, source=self.src)
        (self.src / "botforge" / "guide.md").write_text("upstream guide")
        (self.src / "botforge" / "SKILL.md").write_text("upstream body")

    def test_a_missing_file_is_added_and_said(self):
        got = skills.seed(dest=self.dest, source=self.src)
        self.assertEqual(got, [])
        self.assertEqual(
            (self.dest / "botforge" / "guide.md").read_text(),
            "upstream guide",
        )
        self.assertEqual(skills.last_added, ["botforge/guide.md"])

    def test_a_file_the_home_has_is_never_overwritten(self):
        skills.seed(dest=self.dest, source=self.src)
        self.assertNotIn(
            "upstream body",
            (self.dest / "botforge" / "SKILL.md").read_text(),
        )

    def test_once_added_a_deleted_file_stays_deleted(self):
        skills.seed(dest=self.dest, source=self.src)
        (self.dest / "botforge" / "guide.md").unlink()
        skills.seed(dest=self.dest, source=self.src)
        self.assertFalse((self.dest / "botforge" / "guide.md").exists())
        self.assertEqual(skills.last_added, [])

    def test_a_link_inside_the_skill_is_not_followed_out(self):
        outside = self.tmp / "outside"
        outside.mkdir()
        (self.src / "botforge" / "refs").mkdir()
        (self.src / "botforge" / "refs" / "a.md").write_text("x")
        (self.dest / "botforge" / "refs").symlink_to(outside)
        skills.seed(dest=self.dest, source=self.src)
        self.assertFalse((outside / "a.md").exists())

    def test_a_removed_skill_gets_nothing(self):
        import shutil

        shutil.rmtree(self.dest / "botforge")
        skills.seed(dest=self.dest, source=self.src)
        self.assertFalse((self.dest / "botforge").exists())


class BootSaysWhatWasAdded(unittest.TestCase):
    def setUp(self):
        self.addCleanup(skills.last_added.clear)

    def test_the_note_names_each_skill_and_its_count(self):
        skills.last_added[:] = [
            "systematic-debugging/a.md",
            "systematic-debugging/b.md",
            "writing-plans/c.md",
        ]
        note = skills.seed_note()
        self.assertIn("systematic-debugging (2)", note)
        self.assertIn("writing-plans (1)", note)
        self.assertIn("3 files", note)

    def test_nothing_added_says_nothing(self):
        self.assertEqual(skills.seed_note(), "")

    def test_boot_holds_it_for_under_the_banner(self):
        import inspect

        from yvsai.app import Repl

        # As one row with the files folded: the sentence named every
        # skill with its count.
        self.assertIn("_seed_row()", inspect.getsource(Repl.boot))


class TheVendoredSkillsAreWhole(unittest.TestCase):
    """Each folder is superpowers 6.3.0's, whose SKILL.md files these match
    byte for byte, with its MIT notice."""

    NAMED = {
        "brainstorming": (
            "visual-companion.md",
            "spec-document-reviewer-prompt.md",
        ),
        "requesting-code-review": ("code-reviewer.md",),
        "subagent-driven-development": (
            "implementer-prompt.md",
            "task-reviewer-prompt.md",
            "re-review-prompt.md",
        ),
        "systematic-debugging": (
            "root-cause-tracing.md",
            "defense-in-depth.md",
            "condition-based-waiting.md",
            "find-polluter.sh",
        ),
        "test-driven-development": ("writing-good-tests.md",),
        "writing-plans": ("plan-document-reviewer-prompt.md",),
        "writing-skills": (
            "anthropic-best-practices.md",
            "graphviz-conventions.dot",
            "persuasion-principles.md",
            "render-graphs.js",
            "testing-skills-with-subagents.md",
        ),
    }

    def test_the_files_their_texts_name_are_there(self):
        src = skills._seed_source()
        for name, files in self.NAMED.items():
            for f in files:
                with self.subTest(skill=name, file=f):
                    self.assertTrue((src / name / f).is_file())

    def test_a_script_runs(self):
        src = skills._seed_source()
        f = src / "systematic-debugging" / "find-polluter.sh"
        self.assertTrue(os.access(f, os.X_OK))

    def test_each_carries_its_notice(self):
        src = skills._seed_source()
        for name in SUPERPOWERS:
            with self.subTest(skill=name):
                text = (src / name / "LICENSE.txt").read_text()
                self.assertIn("MIT License", text)
                self.assertIn("Jesse Vincent", text)


SUPERPOWERS = (
    "using-superpowers",
    "brainstorming",
    "writing-plans",
    "executing-plans",
    "subagent-driven-development",
    "dispatching-parallel-agents",
    "test-driven-development",
    "systematic-debugging",
    "verification-before-completion",
    "requesting-code-review",
    "receiving-code-review",
    "finishing-a-development-branch",
    "using-git-worktrees",
    "writing-skills",
)


SHIPPED = {
    "using-superpowers",
    "brainstorming",
    "writing-plans",
    "executing-plans",
    "subagent-driven-development",
    "dispatching-parallel-agents",
    "test-driven-development",
    "systematic-debugging",
    "verification-before-completion",
    "requesting-code-review",
    "receiving-code-review",
    "finishing-a-development-branch",
    "using-git-worktrees",
    "writing-skills",
    # yvsai's own manual, which the doctor hands the model with a report.
    "yvsai",
    # The workflow script API, loaded before the model writes one.
    "workflows",
}


class SeedSource(unittest.TestCase):
    def test_the_real_bundle_carries_exactly_the_shipped_set(self):
        # The package data the build vendors and a source checkout
        # share.
        src = skills._seed_source()
        self.assertIsNotNone(src, "no data/skills bundle found")
        names = {d.name for d in src.iterdir() if (d / "SKILL.md").is_file()}
        self.assertEqual(names, SHIPPED)

    def test_the_document_skills_are_not_shipped(self):
        # Their licence forbids redistribution, so neither the package
        # data nor the npm build carries them.
        src = skills._seed_source()
        for name in ("docx", "pdf", "pptx", "xlsx", "frontend-design"):
            with self.subTest(skill=name):
                self.assertFalse((src / name).exists())


if __name__ == "__main__":
    unittest.main()
