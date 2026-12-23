"""One row per conversation: /save names it, /new does not copy it."""

from __future__ import annotations

import io
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace as NS

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.core.client import Message  # noqa: E402
from yvsai.store import settings as store  # noqa: E402
from yvsai.store.db import db  # noqa: E402
from yvsai.ui import theme  # noqa: E402


class _Live(unittest.TestCase):
    """A conversation that already has its row, as _remember_turn leaves it."""

    def setUp(self):
        from yvsai.ui import render

        self.buf = io.StringIO()
        self.addCleanup(render.set_sink, render._sink)
        render.set_sink(self.buf)
        self.history = [
            Message(role="user", content="hello there"),
            Message(role="assistant", content="hi"),
        ]
        d = db()
        self.sid = d.new_session("", {})
        for i, m in enumerate(self.history):
            d.add_message(self.sid, i, m.role, m.content, None, None, None)
        d.set_title(self.sid, "hello there")
        self.before = len(store.list_conversations())

    def app(self):
        return NS(
            t=theme.get("fool"),
            history=list(self.history),
            settings={},
            model=None,
            _session_id=self.sid,
            _titles_written=0,
            screen=None,
        )


class SaveNamesTheLiveRow(_Live):
    def test_save_renames_rather_than_copies(self):
        from yvsai.commands.session import cmd_save

        app = self.app()
        cmd_save(app, "mytest")
        self.assertEqual(len(store.list_conversations()), self.before)
        self.assertEqual(db().get_title(self.sid), "mytest")
        self.assertEqual(app._session_id, self.sid)

    def test_a_name_you_gave_is_not_retitled_later(self):
        from yvsai.commands.session import cmd_save

        app = self.app()
        cmd_save(app, "mytest")
        for n in (100, 1000):
            self.assertFalse(store.title_due(n, app._titles_written))


class NewDoesNotDuplicate(_Live):
    def test_new_leaves_one_row_behind(self):
        from yvsai.commands import session as S

        self.addCleanup(setattr, S, "reset_for_new", S.reset_for_new)
        S.reset_for_new = lambda app: None
        S.cmd_new(self.app(), "")
        self.assertEqual(len(store.list_conversations()), self.before)
        self.assertIn("hello there", self.buf.getvalue())


if __name__ == "__main__":
    unittest.main()
