"""/context reports exactly the bytes that get sent."""

from __future__ import annotations

import io
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace as NS

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))


class NoRowForBytesThatAreNotSent(unittest.TestCase):
    def test_context_has_no_lessons_bucket(self):
        from yvsai.commands.session import cmd_context
        from yvsai.store import lessons
        from yvsai.ui import render, theme

        prev = lessons.store.pinned_block
        lessons.store.pinned_block = lambda scope: (
            "## Learned about this user\n- prefers pytest\n" * 5
        )
        self.addCleanup(setattr, lessons.store, "pinned_block", prev)
        buf = io.StringIO()
        old = render._sink
        render.set_sink(buf)
        self.addCleanup(render.set_sink, old)
        app = NS(
            t=theme.get("fool"),
            screen=None,
            _system_text=lambda: "soul " * 50,
            pages_mem=None,
            history=[],
            effective_ctx=lambda: 32768,
            _last_prompt_tokens=0,
            _scope="proj",
        )
        cmd_context(app, "")
        self.assertNotIn("Lessons", buf.getvalue())
