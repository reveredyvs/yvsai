from __future__ import annotations

import io
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as NS

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))


def _write(root: Path, rel: str, text: str) -> Path:
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)
    return p


def _skill(name: str, desc: str = "", body: str = "body") -> str:
    d = f"description: {desc}\n" if desc else ""
    return f"---\nname: {name}\n{d}---\n\n{body}\n"


class _Cmd(unittest.TestCase):
    def setUp(self):
        from yvsai.store import skills as sk
        from yvsai.ui import render, theme

        self.buf = io.StringIO()
        self.addCleanup(render.set_sink, render._sink)
        render.set_sink(self.buf)
        self.t = theme.get("fool")
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(setattr, sk, "index", sk.index)
        sk.index = sk.SkillIndex(self.root)
        self.sk = sk
        self.src = Path(tempfile.mkdtemp())
        self.asked: list[tuple[str, str]] = []
        self.told: list = []

    def run_(self, arg: str, answer: str = "once") -> str:
        from yvsai.commands.skills import cmd_skills

        def ask(what, why, **k):
            self.asked.append((what, why))
            return answer

        app = NS(
            t=self.t,
            screen=NS(ask_approval=ask),
            _on_prompt_change=lambda: None,
            _skills_installed=self.told.append,
        )
        cmd_skills(app, f"install {arg}")
        return self.buf.getvalue()


class AFolderInstalls(_Cmd):
    def test_it_does(self):
        _write(self.src, "pdf/SKILL.md", _skill("pdf", "Use for PDFs."))
        _write(self.src, "pdf/scripts/fill.py", "print(1)")
        self.run_(str(self.src / "pdf"))
        self.assertTrue((self.root / "pdf/scripts/fill.py").is_file())
        self.assertIn("pdf", self.sk.index.names())
        self.assertEqual([c.name for c in self.told[0]], ["pdf"])

    def test_the_card_names_its_scripts_and_the_skills_inside(self):
        _write(self.src, "pack/SKILL.md", _skill("pack", "Use for packs."))
        _write(self.src, "pack/alpha/SKILL.md", _skill("alpha", "Alpha."))
        _write(self.src, "pack/alpha/run.sh", "echo")
        self.run_(str(self.src / "pack"))
        card, _ = self.asked[0]  # the slot that wraps, not the one row
        self.assertIn("alpha/run.sh", card)
        self.assertIn("1 skill inside", card)


class AllNamesThemBeforeItAsks(_Cmd):
    def test_the_card_names_every_skill(self):
        for n in ("docx", "pdf", "xlsx"):
            _write(self.src, f"{n}/SKILL.md", _skill(n, f"Use for {n}."))
        self.run_(f"{self.src} --all")
        what, why = self.asked[0]
        for n in ("docx", "pdf", "xlsx"):
            self.assertIn(n, what + why)
        self.assertEqual(
            sorted(self.sk.index.names()), ["docx", "pdf", "xlsx"]
        )


class AnInstalledSkillIsReplacedOnlyWhenAsked(_Cmd):
    def setUp(self):
        super().setUp()
        _write(self.root, "pdf/SKILL.md", _skill("pdf", "Mine."))
        _write(self.root, "pdf/mine.md", "my edits")
        _write(self.src, "pdf/SKILL.md", _skill("pdf", "Upstream."))

    def test_without_it_nothing_changes(self):
        out = self.run_(str(self.src / "pdf"))
        self.assertEqual(self.asked, [])
        self.assertIn("--replace", out)
        self.assertTrue((self.root / "pdf/mine.md").exists())

    def test_with_it_the_card_says_so_and_the_old_copy_is_kept(self):
        self.run_(f"{self.src / 'pdf'} --replace")
        card, _ = self.asked[0]
        self.assertIn("replaces the installed pdf", card)
        self.assertFalse((self.root / "pdf/mine.md").exists())
        kept = list((self.root / ".archive").glob("pdf-*/mine.md"))
        self.assertEqual(len(kept), 1)

    def test_a_no_keeps_the_old_one(self):
        self.run_(f"{self.src / 'pdf'} --replace", answer="deny")
        self.assertTrue((self.root / "pdf/mine.md").exists())


class OneTheIndexWouldRefuseIsNotInstalled(_Cmd):
    def test_it_says_why(self):
        _write(self.src, "bare/SKILL.md", _skill("bare"))
        out = self.run_(str(self.src / "bare"))
        self.assertEqual(self.asked, [])
        self.assertIn("no description", out)
        self.assertFalse((self.root / "bare").exists())


class AnotherHostIsStillThePersons(_Cmd):
    """The user typed the address, so an https archive anywhere is theirs to
    fetch."""

    def test_it_is_resolved(self):
        from yvsai.store import skill_install as si

        got = []
        self.addCleanup(setattr, si, "download", si.download)

        def fake(url, timeout=60, on_hop=None):
            got.append((url, on_hop))
            raise OSError("offline")

        si.download = fake
        out = self.run_("https://example.com/pack.skill")
        self.assertEqual(got, [("https://example.com/pack.skill", None)])
        self.assertIn("offline", out)


if __name__ == "__main__":
    unittest.main()
