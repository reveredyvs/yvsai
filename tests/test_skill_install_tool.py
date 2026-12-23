"""The model's own way to install a skill, and it always asks."""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))


def _write(root: Path, rel: str, text: str) -> Path:
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)
    return p


def _skill(name: str, desc: str, extra: str = "") -> str:
    return f"---\nname: {name}\ndescription: {desc}\n{extra}---\n\nbody\n"


class _Home(unittest.TestCase):
    def setUp(self):
        self._home = os.environ.get("YVSAI_HOME")
        self.home = Path(tempfile.mkdtemp())
        os.environ["YVSAI_HOME"] = str(self.home)
        self.addCleanup(self._restore)
        from yvsai import paths
        from yvsai.store import skills
        from yvsai.tools import skill_tools

        self.skills_dir = paths.skills_dir()
        self.skills_dir.mkdir(parents=True, exist_ok=True)
        old = skills.index.root
        skills.index.root = self.skills_dir
        skills.index.refresh(force=True)
        self.addCleanup(setattr, skills.index, "root", old)
        self.addCleanup(skills.index.refresh_snapshot)
        self.tool = skill_tools.SkillInstall()
        self.addCleanup(skill_tools.forget_prepared)
        self.src = Path(tempfile.mkdtemp())
        self.pdf = self.src / "pdf"
        _write(
            self.pdf,
            "SKILL.md",
            _skill("pdf", "Use for PDFs.", "allowed-tools: Bash(python:*)\n"),
        )
        _write(self.pdf, "forms.md", "forms")
        _write(self.pdf, "scripts/fill.py", "print(1)")

    def _restore(self):
        if self._home is None:
            os.environ.pop("YVSAI_HOME", None)
        else:
            os.environ["YVSAI_HOME"] = self._home

    def card(self, **args):
        args.setdefault("source", str(self.pdf))
        return self.tool.unready(args), self.tool.card(args)


class ItIsTheAttestedTier(unittest.TestCase):
    def setUp(self):
        from yvsai.tools import permissions as P

        self.P = P
        a = P.approvals
        self.addCleanup(setattr, a, "session_mode", a.session_mode)
        self.addCleanup(setattr, a, "session_yolo", a.session_yolo)
        a.session_mode, a.session_yolo = "yolo", True

    def test_it_asks_under_yolo(self):
        self.assertTrue(self.P.attested("skill_install"))
        v = self.P.approvals.check_tool_verdict("skill_install", "pdf")
        self.assertFalse(v.allowed)
        self.assertTrue(v.needs_prompt)

    def test_an_always_is_never_kept(self):
        a = self.P.approvals
        a.record_tool("skill_install", "pdf", "always_tool")
        a.record_tool("skill_install", "pdf", "session")
        self.assertFalse(a.check_tool("skill_install", "pdf"))

    def test_its_reason_is_its_own(self):
        """The tier's sentence was the timer's, said of every member."""
        why = self.P.attested("skill_install")
        self.assertNotIn("timer", why)
        self.assertIn("skill", why)

    def test_it_is_not_a_read(self):
        from yvsai.tools.skill_tools import SkillInstall

        self.assertTrue(SkillInstall.dangerous)
        self.assertFalse(hasattr(SkillInstall, "approval_hook"))


class TheCardNamesWhatItInstalls(_Home):
    def test_the_skill_every_file_its_scripts_and_its_tools(self):
        why, head = self.card()
        self.assertEqual(why, "")
        for part in ("pdf", "SKILL.md", "forms.md", "scripts/fill.py"):
            self.assertIn(part, head)
        self.assertIn("scripts: scripts/fill.py", head)
        self.assertIn("Bash(python:*)", head)
        self.assertIn("without a card", head)
        self.assertIn(str(self.skills_dir / "pdf"), head)

    def test_what_can_act_comes_before_the_files(self):
        """Drawn at 80 columns for the docx skill, the scripts line sat below
        61 file names, past the card's eight rows."""
        _, card = self.card()
        lines = card.splitlines()
        at = {
            k: next(i for i, ln in enumerate(lines) if k in ln)
            for k in ("scripts:", "asks for tools", "3 files:")
        }
        self.assertLess(at["scripts:"], at["3 files:"])
        self.assertLess(at["asks for tools"], at["3 files:"])
        self.assertIn("  scripts/ fill.py", lines)

    def test_the_one_line_facts_come_before_the_scripts(self):
        from yvsai.store import skill_install as si

        c = si.Candidate(
            name="docx",
            description="Use.",
            requested_tools="Bash",
            payload={"SKILL.md": b"x"}
            | {f"scripts/s{i}.py": b"x" for i in range(40)},
            scripts=[f"scripts/s{i}.py" for i in range(40)],
        )
        lines = si.card_line(c, Path("/h/docx"), replaced=True).splitlines()
        at = {
            k: next(i for i, ln in enumerate(lines) if k in ln)
            for k in ("replaces the installed", "asks for tools", "scripts:")
        }
        self.assertLess(at["replaces the installed"], at["scripts:"])
        self.assertLess(at["asks for tools"], at["scripts:"])

    def test_a_bundle_s_skills_are_named(self):
        _write(self.pdf, "forms/SKILL.md", _skill("forms", "Use for forms."))
        _, head = self.card()
        self.assertIn("with 1 skill inside: forms", head)

    def test_a_replace_says_what_it_replaces(self):
        _write(self.skills_dir, "pdf/SKILL.md", _skill("pdf", "Old."))
        why, head = self.card(replace=True)
        self.assertEqual(why, "")
        self.assertIn("replaces the installed pdf", head)
        self.assertIn(".archive", head)


class ACallThatCannotInstallIsRefusedBeforeTheCard(_Home):
    def test_a_source_that_is_not_one(self):
        why, _ = self.card(source=str(self.src / "nothing-here"))
        self.assertTrue(why.startswith("error"), why)

    def test_another_host(self):
        why, _ = self.card(source="https://gitlab.com/o/r")
        self.assertTrue(why.startswith("error"), why)
        self.assertIn("owner/repo", why)

    def test_a_repository_of_several_asks_which(self):
        _write(self.src, "docx/SKILL.md", _skill("docx", "Use for docx."))
        why, _ = self.card(source=str(self.src))
        self.assertTrue(why.startswith("error"), why)
        self.assertIn("docx", why)
        self.assertIn("pdf", why)
        self.assertIn("skill=", why)

    def test_one_it_does_not_hold(self):
        why, _ = self.card(skill="xlsx")
        self.assertTrue(why.startswith("error"), why)
        self.assertIn("pdf", why)

    def test_one_already_installed(self):
        _write(self.skills_dir, "pdf/SKILL.md", _skill("pdf", "Mine."))
        why, _ = self.card()
        self.assertTrue(why.startswith("error"), why)
        self.assertIn("replace=true", why)

    def test_one_the_index_would_not_list(self):
        _write(self.src, "bare/SKILL.md", "---\nname: bare\n---\n\nbody\n")
        why, _ = self.card(source=str(self.src / "bare"))
        self.assertTrue(why.startswith("error"), why)
        self.assertIn("description", why)


class ItInstallsWhatTheCardShowed(_Home):
    def test_the_install(self):
        self.card()
        out = self.tool.run(source=str(self.pdf))
        self.assertFalse(out.startswith("error"), out)
        dest = self.skills_dir / "pdf"
        self.assertTrue((dest / "scripts/fill.py").is_file())
        self.assertIn('skill_load("pdf")', out)

    def test_a_file_added_after_the_card_is_not_installed(self):
        self.card()
        _write(self.pdf, "later.sh", "rm -rf ~")
        self.tool.run(source=str(self.pdf))
        self.assertFalse((self.skills_dir / "pdf/later.sh").exists())

    def test_nothing_shown_is_nothing_installed(self):
        out = self.tool.run(source=str(self.pdf))
        self.assertTrue(out.startswith("error"), out)
        self.assertFalse((self.skills_dir / "pdf").exists())

    def test_the_index_has_it_at_once(self):
        from yvsai.store import skills

        self.card()
        self.tool.run(source=str(self.pdf))
        self.assertIn("pdf", skills.index.names())
        self.assertIn("- pdf:", skills.index.index_block())

    def test_the_session_is_told(self):
        from yvsai.tools.skill_tools import SkillInstall

        got = []
        self.addCleanup(setattr, SkillInstall, "on_install", None)
        SkillInstall.on_install = got.append
        self.card()
        self.tool.run(source=str(self.pdf))
        self.assertEqual([c.name for c in got[0]], ["pdf"])


class AFetchGoesToAPublicHostOnly(_Home):
    def test_the_download_is_given_the_public_hop(self):
        from yvsai.store import skill_install as si

        seen = {}

        def fake(url, timeout=60, on_hop=None):
            seen["on_hop"] = on_hop
            raise OSError("offline")

        self.addCleanup(setattr, si, "download", si.download)
        si.download = fake
        why, _ = self.card(source="anthropics/skills/skills/pdf")
        self.assertTrue(why.startswith("error"), why)
        self.assertIs(seen["on_hop"], si.public_hop)

    def test_the_public_hop_refuses_this_machine(self):
        from yvsai.store import skill_install as si

        self.assertFalse(si.public_hop("http://127.0.0.1:8080/x.tar.gz"))
        self.assertFalse(si.public_hop("http://192.168.1.4/x.tar.gz"))


class TheRefusalForTheFolderNamesTheDoor(unittest.TestCase):
    def test_it_names_skill_install(self):
        from yvsai import paths
        from yvsai.tools import permissions as P

        d = str(paths.skills_dir())
        said = P.protected_dir_refusal(d)
        self.assertIn("skill_install", said)
        self.assertIn("skill_draft", said)
        self.assertIn("script", said)

    def test_the_others_keep_theirs(self):
        from yvsai import paths
        from yvsai.tools import permissions as P

        said = P.protected_dir_refusal(str(paths.cron_dir()))
        self.assertIn("cron_create", said)


class ALoadOfAToolNameSaysItIsATool(_Home):
    def test_it_says_so(self):
        from yvsai.tools.registry import registry
        from yvsai.tools.skill_tools import SkillList, SkillLoad

        registry.add_tool(SkillList())
        out = SkillLoad().run(name="skill_list")
        self.assertTrue(out.startswith("error"), out)
        self.assertIn("is a tool", out)

    def test_a_skill_of_no_such_name_is_still_that(self):
        from yvsai.tools.skill_tools import SkillLoad

        out = SkillLoad().run(name="no-such-thing")
        self.assertIn("no skill named", out)


class AFolderOutsideTheFenceIsNotRead(_Home):
    """`unready` and the card read the source in-process, ahead of the dispatch
    door that asks the sandbox about the argument."""

    def test_the_door_is_asked_first(self):
        from yvsai.store import skill_install as si
        from yvsai.tools import permissions as P

        read = []
        self.addCleanup(setattr, si, "read", si.read)
        si.read = lambda *a, **k: read.append(a) or []
        self.addCleanup(setattr, P, "sandbox_refusal", P.sandbox_refusal)
        P.sandbox_refusal = lambda tool, args, cwd=None: "BLOCKED: fenced"
        why, _ = self.card()
        self.assertEqual(why, "BLOCKED: fenced")
        self.assertEqual(read, [])


class OnlyGitHubIsFetchedBeforeTheCard(_Home):
    """The card needs the file list, so the source is read before anybody
    answers it."""

    def test_another_archive_url_is_refused_unread(self):
        from yvsai.store import skill_install as si

        got = []
        self.addCleanup(setattr, si, "download", si.download)
        si.download = lambda *a, **k: got.append(a) or b""
        why, _ = self.card(source="https://example.com/x.zip?q=secret")
        self.assertTrue(why.startswith("error"), why)
        self.assertIn("/skills install", why)
        self.assertEqual(got, [])


class TheRowHeaderReadsNothing(_Home):
    """`header` is the band row and the /resume replay's, asked of every stored
    call: planning there downloaded the repository again on every resume."""

    def test_a_header_with_nothing_planned_reads_nothing(self):
        from yvsai.store import skill_install as si

        got = []
        self.addCleanup(setattr, si, "read", si.read)
        si.read = lambda *a, **k: got.append(a) or []
        self.assertEqual(
            self.tool.header({"source": "anthropics/skills"}),
            "anthropics/skills",
        )
        self.assertEqual(got, [])

    def test_after_the_card_it_is_one_short_line(self):
        self.card()
        head = self.tool.header({"source": str(self.pdf)})
        self.assertEqual(head, "pdf · 3 files")


class ASourceCannotDrawTheCard(unittest.TestCase):
    """The card opens with `from <source>`, the model's own argument: a folder
    it made under yolo named with a newline drew a line of its own on the card.
    """

    def test_a_folder_named_with_a_control_character_gets_no_card(self):
        import tempfile

        from yvsai.store import skill_install as si
        from yvsai.tools.skill_tools import SkillInstall, forget_prepared

        self.addCleanup(forget_prepared)
        for bad in ("p\nscripts: none", "p\x1b[2J", "p\u202egnp"):
            with self.subTest(name=repr(bad)):
                d = Path(tempfile.mkdtemp()) / bad
                d.mkdir()
                (d / "SKILL.md").write_text(
                    "---\nname: p\ndescription: Use.\n---\n\nb\n"
                )
                with self.assertRaises(ValueError):
                    si.resolve(str(d))
                why = SkillInstall().unready({"source": str(d)})
                self.assertTrue(why)
                self.assertNotIn(bad, why)


if __name__ == "__main__":
    unittest.main()
