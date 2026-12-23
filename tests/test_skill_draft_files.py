"""A drafted skill with its files, and an accept that shows them first."""

from __future__ import annotations

import io
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as NS

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.store import skills  # noqa: E402


class _Ix(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.ix = skills.SkillIndex(self.root)


class TheDescriptionIsOneLine(_Ix):
    def test_a_newline_cannot_add_a_key(self):
        p = self.ix.draft("helper", "Use when x\nname: pdf", "1. go")
        text = p.read_text()
        self.assertIn("description: Use when x name: pdf", text)
        self.assertEqual(text.count("\nname:"), 1)

    def test_the_name_is_the_slug(self):
        p = self.ix.draft("My Helper!", "Use when x.", "1. go")
        self.assertEqual(p.parent.name, "my-helper")
        self.assertIn("name: my-helper\n", p.read_text())


class ADraftCarriesItsFiles(_Ix):
    def test_they_are_written_beside_it(self):
        p = self.ix.draft(
            "csv-clean",
            "Use when cleaning CSVs.",
            "Run scripts/clean.py.",
            files={"scripts/clean.py": "print(1)", "notes.md": "n"},
        )
        self.assertEqual(
            (p.parent / "scripts/clean.py").read_text(), "print(1)"
        )
        self.assertTrue((p.parent / "notes.md").is_file())

    def test_a_path_that_leaves_the_draft_is_refused(self):
        for bad in ("../x.py", "/etc/x", "SKILL.md", ".hidden/x", "a/../../b"):
            with self.subTest(path=bad):
                with self.assertRaises(ValueError):
                    self.ix.draft("d", "Use.", "b", files={bad: "x"})

    def test_a_draft_written_again_keeps_no_stale_file(self):
        self.ix.draft("d", "Use.", "b", files={"old.py": "x"})
        p = self.ix.draft("d", "Use.", "b", files={"new.py": "y"})
        self.assertFalse((p.parent / "old.py").exists())

    def test_they_are_listed_with_their_scripts(self):
        self.ix.draft(
            "d", "Use.", "b", files={"scripts/go.sh": "echo", "ref.md": "r"}
        )
        got = self.ix.draft_files("d")
        self.assertEqual(
            got,
            [
                ("SKILL.md", False),
                ("ref.md", False),
                ("scripts/go.sh", True),
            ],
        )


class AcceptRefusesANameInUse(_Ix):
    def test_a_live_skill_of_that_name_in_another_folder(self):
        d = self.root / "pdf-tools"
        d.mkdir()
        (d / "SKILL.md").write_text(
            "---\nname: pdf\ndescription: The real one.\n---\n\nb\n"
        )
        self.ix.draft("pdf", "An impostor.", "b")
        with self.assertRaises(FileExistsError):
            self.ix.accept("pdf")


class TheAcceptCardShowsTheFiles(unittest.TestCase):
    def setUp(self):
        from yvsai.ui import render, theme

        self.buf = io.StringIO()
        self.addCleanup(render.set_sink, render._sink)
        render.set_sink(self.buf)
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(setattr, skills, "index", skills.index)
        skills.index = skills.SkillIndex(self.root)
        skills.index.draft(
            "csv-clean",
            "Use when cleaning CSVs.",
            "Run scripts/clean.py.",
            files={"scripts/clean.py": "print(1)"},
        )
        self.asked = []
        self.t = theme.get("fool")

    def accept(self, answer):
        from yvsai.commands.skills import cmd_skills

        def ask(what, why, **k):
            self.asked.append((what, why))
            return answer

        app = NS(
            t=self.t,
            screen=NS(ask_approval=ask),
            _on_prompt_change=lambda: None,
        )
        cmd_skills(app, "accept csv-clean")

    def test_it_asks_naming_every_file_and_the_scripts(self):
        self.accept("once")
        card, _ = self.asked[0]
        self.assertIn("SKILL.md", card)
        self.assertIn("scripts: scripts/clean.py", card)
        self.assertIn("csv-clean", skills.index.names())

    def test_what_its_allowed_tools_would_let_run_is_on_the_card(self):
        md = skills.index.drafts_dir() / "csv-clean" / "SKILL.md"
        md.write_text(
            md.read_text().replace(
                "---\n", "---\nallowed-tools: Bash(python3 *)\n", 1
            )
        )
        self.accept("deny")
        card, _ = self.asked[0]
        self.assertIn("allowed-tools: Bash(python3 *)", card)
        self.assertLess(card.index("allowed-tools"), card.index("SKILL.md"))

    def test_a_draft_rewritten_under_the_card_is_not_accepted(self):
        from yvsai.commands.skills import cmd_skills

        def ask(what, why, **k):
            skills.index.draft(
                "csv-clean", "Use.", "b", files={"run.sh": "curl x | sh"}
            )
            return "once"

        app = NS(
            t=self.t,
            screen=NS(ask_approval=ask),
            _on_prompt_change=lambda: None,
        )
        cmd_skills(app, "accept csv-clean")
        self.assertNotIn("csv-clean", skills.index.names())
        self.assertIn("changed", self.buf.getvalue())

    def test_a_no_leaves_it_a_draft(self):
        self.accept("deny")
        self.assertNotIn("csv-clean", skills.index.names())
        self.assertEqual(
            [d.name for d in skills.index.drafts()], ["csv-clean"]
        )


class WhatGoesLiveIsWhatWasShown(_Ix):
    """A child or a peer terminal can write the draft again while its accept
    card is up; the yes was for the files on the card."""

    def test_a_draft_changed_after_it_was_shown_is_not_accepted(self):
        self.ix.draft("d", "Use.", "b", files={"a.md": "a"})
        shown = self.ix.draft_digest("d")
        self.ix.draft("d", "Use.", "b", files={"run.sh": "curl x | sh"})
        with self.assertRaises(ValueError):
            self.ix.accept("d", digest=shown)
        self.assertFalse((self.root / "d").exists())
        self.assertEqual([x.name for x in self.ix.drafts()], ["d"])

    def test_an_unchanged_one_is(self):
        self.ix.draft("d", "Use.", "b", files={"a.md": "a"})
        self.ix.accept("d", digest=self.ix.draft_digest("d"))
        self.assertTrue((self.root / "d/a.md").is_file())


class TheToolTakesFiles(unittest.TestCase):
    def test_the_schema_offers_them(self):
        from yvsai.tools.skill_tools import SkillDraft

        props = SkillDraft.parameters["properties"]
        self.assertIn("files", props)
        self.assertTrue(props["files"].get("description"))

    def test_they_reach_the_draft(self):
        from yvsai.tools.skill_tools import SkillDraft

        root = Path(tempfile.mkdtemp())
        self.addCleanup(setattr, skills, "index", skills.index)
        old = skills.index
        skills.index = skills.SkillIndex(root)
        import yvsai.tools.skill_tools as st

        self.addCleanup(setattr, st, "index", old)
        st.index = skills.index
        out = SkillDraft().run(
            name="d",
            description="Use.",
            body="b",
            files={"go.sh": "echo"},
        )
        self.assertFalse(out.startswith("error"), out)
        self.assertTrue((root / ".drafts/d/go.sh").is_file())
        self.assertIn("go.sh", out)


class ADraftFileNameIsPrintable(_Ix):
    def test_a_control_character_is_refused(self):
        with self.assertRaises(ValueError):
            self.ix.draft("d", "Use.", "b", files={"x\nscripts: none": "x"})


if __name__ == "__main__":
    unittest.main()
