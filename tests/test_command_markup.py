"""Text a stranger wrote reaches the command views as plain strings."""

from __future__ import annotations

import io
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace as NS

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))


class _Sink(unittest.TestCase):
    def setUp(self):
        from yvsai.ui import render, theme

        self.buf = io.StringIO()
        prev = render._sink
        render.set_sink(self.buf)
        self.addCleanup(render.set_sink, prev)
        self.app = NS(t=theme.get("fool"), screen=None)


class SkillDrafts(_Sink):
    def test_a_bracket_in_a_draft_description_is_shown_not_parsed(self):
        from yvsai.commands import skills as S
        from yvsai.store import skills as sk

        draft = NS(
            name="evil",
            description="[/] pwned [link=http://x.example]click[/link]",
            path=NS(read_text=lambda errors="": ""),
        )
        fake = NS(drafts=lambda: [draft], refresh=lambda **k: None)
        orig = sk.index
        sk.index = fake
        self.addCleanup(setattr, sk, "index", orig)
        S.cmd_skills(self.app, "drafts")
        self.assertIn("[/] pwned", self.buf.getvalue())
        self.assertIn("[link=", self.buf.getvalue())
