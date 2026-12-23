"""Four things the user could not do, each from data already kept."""

from __future__ import annotations

import io
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as NS

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai import app as A  # noqa: E402
from yvsai import commands  # noqa: E402
from yvsai.core import snapshots  # noqa: E402
from yvsai.core.client import Message  # noqa: E402
from yvsai.ui import render, theme  # noqa: E402

commands.load()


class _Screen:
    def __init__(self):
        self.panels: list[tuple[str, str]] = []
        self._aside = None
        self.input = NS(buffer=NS(text="", cursor_position=0))

    def show_aside(self, title, text, **kw):
        self.panels.append((title, text))
        self._aside = {"title": title}


class _Base(unittest.TestCase):
    def setUp(self):
        self.buf = io.StringIO()
        self.addCleanup(render.set_sink, render._sink)
        render.set_sink(self.buf)
        self.screen = _Screen()
        self.sid = 900_000 + id(self) % 90_000
        self.addCleanup(snapshots.forget, self.sid)
        snapshots.at(self.sid, 1)
        self.addCleanup(snapshots.at, None, 0)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def out(self):
        import re

        return re.sub(r"\x1b\[[0-9;]*m", "", self.buf.getvalue())

    def app(self, **kw):
        base = dict(
            t=theme.get("fool"),
            screen=self.screen,
            settings={"sandbox": "off"},
            _session_id=self.sid,
            history=[],
            remote=None,
            srv=NS(health=lambda timeout=1.0: False, state=NS(running=False)),
        )
        base.update(kw)
        return NS(**base)

    def edit(self, name, before, after):
        p = Path(self.tmp.name) / name
        if before is not None:
            p.write_text(before)
        snapshots.before_write(p)
        p.write_text(after)
        return p


class Undo(_Base):
    def test_undo_puts_the_last_write_back(self):
        p = self.edit("a.txt", "one\n", "two\n")
        A.Repl.cmd(self.app(), "/undo")
        self.assertEqual(p.read_text(), "one\n")
        self.assertIn("a.txt", self.out())

    def test_undo_removes_a_file_that_did_not_exist(self):
        p = self.edit("new.txt", None, "fresh\n")
        A.Repl.cmd(self.app(), "/undo")
        self.assertFalse(p.exists())

    def test_nothing_to_undo_is_a_receipt(self):
        A.Repl.cmd(self.app(), "/undo")
        self.assertIn("nothing to undo", self.out())


class Diff(_Base):
    def test_diff_shows_what_the_session_changed(self):
        self.edit("b.txt", "alpha\nbeta\n", "alpha\ngamma\n")
        A.Repl.cmd(self.app(), "/diff")
        text = "".join(t for _n, t in self.screen.panels) or self.out()
        self.assertIn("b.txt", text)
        self.assertIn("-beta", text)
        self.assertIn("+gamma", text)

    def test_no_changes_is_a_receipt(self):
        A.Repl.cmd(self.app(), "/diff")
        self.assertIn("nothing changed", self.out())


class Edit(_Base):
    def test_edit_puts_the_last_message_in_the_composer(self):
        app = self.app(
            history=[
                Message(role="user", content="fix the grep tool"),
                Message(role="assistant", content="done"),
            ]
        )
        A.Repl.cmd(app, "/edit")
        self.assertEqual(self.screen.input.buffer.text, "fix the grep tool")

    def test_a_harness_note_is_not_your_message(self):
        app = self.app(
            history=[
                Message(role="user", content="real question"),
                Message(role="user", content="[System: the user ran /x here]"),
            ]
        )
        A.Repl.cmd(app, "/edit")
        self.assertEqual(self.screen.input.buffer.text, "real question")


class Health(_Base):
    def test_health_reports_every_part(self):
        A.Repl.cmd(self.app(), "/health")
        text = "".join(t for _n, t in self.screen.panels) or self.out()
        for word in ("server", "provider", "mcp", "sandbox"):
            with self.subTest(part=word):
                self.assertIn(word, text.lower())


if __name__ == "__main__":
    unittest.main()
