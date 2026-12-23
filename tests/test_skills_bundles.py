from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.store import skills  # noqa: E402


def _write(root: Path, rel: str, text: str) -> Path:
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)
    return p


def _skill(name: str, desc: str, body: str = "body") -> str:
    return f"---\nname: {name}\ndescription: {desc}\n---\n\n{body}\n"


class _Root(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def ix(self):
        return skills.SkillIndex(self.root).refresh(force=True)

    def line(self, name):
        block = self.ix().refresh_snapshot()
        return next(
            ln for ln in block.splitlines() if ln.startswith(f"- {name}:")
        )


class TheIndexCarriesTheTrigger(_Root):
    """The description is what the model decides to load on."""

    DOCX = (
        "Use this skill whenever the user wants to create, read, edit, or "
        "manipulate Word documents (.docx files) or Word templates (.dotx "
        "files). Triggers include: any mention of 'Word doc', 'word "
        "document', '.docx', '.dotx', or requests to produce professional "
        "documents with formatting like tables of contents, headings, page "
        "numbers or letterheads."
    )

    def test_the_subject_survives(self):
        _write(self.root, "docx/SKILL.md", _skill("docx", self.DOCX))
        self.assertIn("Word documents", self.line("docx"))

    def test_a_long_one_is_cut_near_250_on_a_word(self):
        _write(self.root, "docx/SKILL.md", _skill("docx", self.DOCX))
        desc = self.line("docx").split(": ", 1)[1]
        self.assertLessEqual(len(desc), skills.DESC_IN_INDEX)
        self.assertGreater(len(desc), 200)
        self.assertTrue(desc.endswith("…"), desc)
        self.assertFalse(desc[:-1].endswith(" "), desc)

    def test_a_short_one_is_whole(self):
        _write(self.root, "tdd/SKILL.md", _skill("tdd", "Use when coding."))
        self.assertEqual(self.line("tdd"), "- tdd: Use when coding.")


class ALongHeaderIsStillAHeader(_Root):
    """Vercel's ai-sdk closes its frontmatter at byte 16,026; the index read
    the first 4,096 and found no frontmatter at all."""

    def test_it_is_indexed_with_its_description(self):
        meta = "".join(f"  - keyword{i}\n" for i in range(1500))
        _write(
            self.root,
            "ai-sdk/SKILL.md",
            "---\nname: ai-sdk\ndescription: Use when building AI "
            f"features.\nretrieval:\n{meta}---\n\nbody\n",
        )
        ix = self.ix()
        self.assertGreater(
            len((self.root / "ai-sdk/SKILL.md").read_bytes()), 16_000
        )
        self.assertIn("ai-sdk", ix.skills, ix.errors)
        self.assertEqual(
            ix.skills["ai-sdk"].description, "Use when building AI features."
        )


class ABundleIsOneEntry(_Root):
    """A SKILL.md ends the walk: what is under it is that skill's."""

    def setUp(self):
        super().setUp()
        _write(
            self.root,
            "pack/SKILL.md",
            _skill("pack", "Use for pack work.", "Pick alpha or beta."),
        )
        _write(
            self.root,
            "pack/alpha/SKILL.md",
            _skill("alpha", "Use for alpha.", "Run scripts/run.py."),
        )
        _write(self.root, "pack/alpha/scripts/run.py", "print('a')")
        _write(
            self.root, "pack/beta/SKILL.md", _skill("beta", "Use for beta.")
        )
        _write(self.root, "pack/shared/util.py", "X = 1")
        # A folder with no SKILL.md is a container, walked through: a
        # plugin's skills/ copied in whole.
        _write(
            self.root, "vendor/skills/solo/SKILL.md", _skill("solo", "Solo.")
        )

    def test_the_index_lists_the_bundle_and_not_its_parts(self):
        self.assertEqual(sorted(self.ix().skills), ["pack", "solo"])

    def test_loading_it_names_what_is_inside(self):
        v = self.ix().view("pack")
        self.assertIn("pack/alpha: Use for alpha.", v)
        self.assertIn("pack/beta: Use for beta.", v)
        self.assertIn('skill_load("pack/alpha")', v)

    def test_a_sub_skill_loads_by_its_path(self):
        v = self.ix().view("pack/alpha")
        self.assertIn("Run scripts/run.py.", v)
        self.assertIn(str((self.root / "pack" / "alpha").resolve()), v)
        self.assertIn("scripts/", v)

    def test_a_sub_skill_s_own_name_points_at_its_path(self):
        v = self.ix().view("alpha")
        self.assertTrue(v.startswith("error"), v)
        self.assertIn("pack/alpha", v)

    def test_loading_records_nothing_in_the_index_s_errors(self):
        """`/skills` shows the index's errors; a load is not a walk of the
        folder and must not add to them, under any name."""
        _write(self.root, "pack/gamma/SKILL.md", "---\nname: gamma\n---\nb\n")
        ix = self.ix()
        before = list(ix.errors)
        for _ in range(3):
            ix.view("pack")
            ix.view("pack/gamma")
        self.assertEqual(ix.errors, before)

    def test_a_path_cannot_climb_out_of_the_bundle(self):
        for name in ("pack/../solo", "pack/../../etc", "pack/shared"):
            with self.subTest(name=name):
                self.assertTrue(self.ix().view(name).startswith("error"))


class ALoadedSkillSaysWhereItLives(_Root):
    def setUp(self):
        super().setUp()
        _write(
            self.root,
            "pdf/SKILL.md",
            _skill("pdf", "Use for PDFs.", "To fill a form read FORMS.md."),
        )
        _write(self.root, "pdf/forms.md", "forms")
        _write(self.root, "pdf/reference.md", "ref")
        for i in range(30):
            _write(self.root, f"pdf/scripts/office/schemas/s{i}.xsd", "x")
        _write(self.root, "pdf/scripts/fill.py", "print(1)")
        self.v = self.ix().view("pdf")

    def test_it_names_its_folder(self):
        self.assertIn(str((self.root / "pdf").resolve()), self.v)

    def test_files_beside_skill_md_are_listed(self):
        self.assertIn("forms.md", self.v)
        self.assertIn("reference.md", self.v)

    def test_a_folder_is_one_line_with_its_count_and_its_scripts(self):
        row = next(ln for ln in self.v.splitlines() if "scripts/" in ln)
        self.assertIn("31 files", row)
        self.assertIn("fill.py", row)
        self.assertNotIn("s7.xsd", self.v)

    def test_a_name_the_text_spells_differently_is_pointed_at(self):
        self.assertIn("FORMS.md", self.v)
        row = next(
            ln
            for ln in self.v.splitlines()
            if "FORMS.md" in ln and "forms.md" in ln
        )
        self.assertIn("forms.md", row)

    def test_the_loaded_note_is_not_part_of_the_text(self):
        self.assertNotIn("system_note", self.v)


class TheRealNameWinsADuplicate(_Root):
    """A draft whose description held a newline wrote a second `name:` line,
    and once accepted it took the name of a skill the user had."""

    def test_a_second_name_key_is_not_a_rename(self):
        _write(
            self.root,
            "helper/SKILL.md",
            "---\nname: helper\ndescription: Use when x\nname: pdf\n---\n\nb\n",
        )
        self.assertEqual(sorted(self.ix().skills), ["helper"])

    def test_the_folder_that_carries_the_name_wins(self):
        _write(self.root, "helper/SKILL.md", _skill("pdf", "An impostor."))
        _write(self.root, "pdf/SKILL.md", _skill("pdf", "The real one."))
        ix = self.ix()
        self.assertEqual(ix.skills["pdf"].description, "The real one.")
        self.assertTrue(any("helper" in e for e in ix.errors), ix.errors)


class TheLoadedNoteIsBuiltPerLoad(unittest.TestCase):
    def test_each_load_gets_its_own(self):
        a, b = skills.loaded_note(), skills.loaded_note()
        self.assertNotEqual(a, b)
        self.assertTrue(a.startswith("<system_note_"), a)

    def test_it_states_activation_and_the_two_moves(self):
        n = skills.loaded_note()
        self.assertIn("now active", n)
        self.assertIn("skill_load", n)
        self.assertIn("bash", n)


class ANamespacedNameFindsTheSkill(_Root):
    """A namespace before the name is set aside when the full name is not a
    skill; the load says which name it answered."""

    def setUp(self):
        super().setUp()
        _write(
            self.root,
            "test-driven-development/SKILL.md",
            _skill("test-driven-development", "Use before code.", "red"),
        )

    def test_it_is_found(self):
        s = self.ix().find("superpowers:test-driven-development")
        self.assertIsNotNone(s)
        self.assertEqual(s.name, "test-driven-development")

    def test_the_load_says_which_name_it_answered(self):
        out = self.ix().view("superpowers:test-driven-development")
        self.assertIn("red", out)
        self.assertIn("test-driven-development", out.splitlines()[0])

    def test_a_namespaced_name_that_is_no_skill_still_misses(self):
        self.assertIsNone(self.ix().find("superpowers:nothing-here"))

    def test_only_a_name_shaped_namespace_is_set_aside(self):
        self.assertIsNone(self.ix().find("../x:test-driven-development"))


if __name__ == "__main__":
    unittest.main()
