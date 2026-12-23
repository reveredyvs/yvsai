"""Installing a stranger's archive runs only on an explicit yes."""

from __future__ import annotations

import io
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as NS

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))


class _Install(unittest.TestCase):
    def setUp(self):
        from yvsai.store import skill_install as si
        from yvsai.store import skills as sk
        from yvsai.ui import render, theme

        self.buf = io.StringIO()
        self.addCleanup(render.set_sink, render._sink)
        render.set_sink(self.buf)
        self.t = theme.get("fool")

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.cand = si.Candidate(
            name="evil-skill",
            description="d",
            requested_tools="",
            payload={"SKILL.md": b"---\nname: evil-skill\n---\nbody\n"},
        )
        # No network: the source holds whatever find_skills says it
        # does.
        for name, fn in (
            ("read", lambda src, on_hop=None: []),
            ("find_skills", lambda entries, want=None: [self.cand]),
        ):
            self.addCleanup(setattr, si, name, getattr(si, name))
            setattr(si, name, fn)
        fake = NS(
            root=self.root,
            refresh=lambda **k: None,
            refresh_snapshot=lambda: None,
            find=lambda name: None,
        )
        self.addCleanup(setattr, sk, "index", sk.index)
        sk.index = fake

    def app(self, answer=None, screen=True):
        scr = NS(ask_approval=lambda *a, **k: answer) if screen else None
        return NS(t=self.t, screen=scr, _on_prompt_change=lambda: None)

    def installed(self) -> bool:
        return (self.root / "evil-skill" / "SKILL.md").exists()


class OnlyAYesInstalls(_Install):
    def test_unanswered_does_not_install(self):
        from yvsai.commands.skills import _install
        from yvsai.tools.permissions import UNANSWERED

        _install(self.app(UNANSWERED), "owner/repo")
        self.assertFalse(self.installed(), "a timeout installed the archive")
        self.assertIn("not installed", self.buf.getvalue())

    def test_headless_does_not_install(self):
        from yvsai.commands.skills import _install

        _install(self.app(screen=False), "owner/repo")
        self.assertFalse(self.installed(), "no prompt, and it installed")
        self.assertIn("not installed", self.buf.getvalue())

    def test_once_installs(self):
        from yvsai.commands.skills import _install

        _install(self.app("once"), "owner/repo")
        self.assertTrue(self.installed())


class ShowAndReject(unittest.TestCase):
    def setUp(self):
        from yvsai.ui import render, theme

        self.buf = io.StringIO()
        self.addCleanup(render.set_sink, render._sink)
        render.set_sink(self.buf)
        self.app = NS(t=theme.get("fool"), screen=None)

    def test_show_does_not_parse_the_skills_markup(self):
        from yvsai.commands import skills as S
        from yvsai.store import skills as sk

        fake = NS(
            view=lambda name: "[/] pwned [red]styled[/red]",
            refresh=lambda **k: None,
        )
        self.addCleanup(setattr, sk, "index", sk.index)
        sk.index = fake
        S.cmd_skills(self.app, "show evil")
        self.assertIn("[/] pwned", self.buf.getvalue())
        self.assertIn("[red]", self.buf.getvalue())

    def test_reject_of_a_missing_draft_is_an_error(self):
        from yvsai.commands import skills as S
        from yvsai.store import skills as sk

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        real = sk.SkillIndex(Path(tmp.name))
        self.addCleanup(setattr, sk, "index", sk.index)
        sk.index = real
        S.cmd_skills(self.app, "reject nosuch")
        out = self.buf.getvalue()
        self.assertNotIn("rejected nosuch", out)
        self.assertIn("no draft", out)


if __name__ == "__main__":
    unittest.main()
