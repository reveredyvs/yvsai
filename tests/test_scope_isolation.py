"""A folder's /resume and memory are its own."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from yvsai import app as app_mod
from yvsai.core.client import Message
from yvsai.store.db import Database, _scope_map


class RecentIsScoped(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="yvsai-db-"))
        self.db = Database(self.dir / "x.db")

    def _session(self, scope):
        sid = self.db.new_session("m", {}, scope=scope)
        self.db.add_message(sid, 0, "user", "hi")
        return sid

    def test_a_scope_sees_only_its_own(self):
        a, b = self._session("proj-a"), self._session("proj-b")
        self.assertEqual(
            [r["id"] for r in self.db.recent(scope="proj-a")], [a]
        )
        self.assertEqual(
            [r["id"] for r in self.db.recent(scope="proj-b")], [b]
        )

    def test_no_scope_lists_everything(self):
        a, b = self._session("proj-a"), self._session("proj-b")
        got = {r["id"] for r in self.db.recent()}
        self.assertEqual(got, {a, b})


class BackfillFromDisk(unittest.TestCase):
    def test_scope_map_reads_the_session_directory(self):
        home = Path(tempfile.mkdtemp(prefix="yvsai-home-"))
        (home / "projects" / "github.com-you-repo" / "sessions" / "uu1").mkdir(
            parents=True
        )
        (home / "sessions" / "uu2").mkdir(parents=True)  # legacy global
        m = _scope_map(home)
        self.assertEqual(m.get("uu1"), "github.com-you-repo")
        self.assertEqual(m.get("uu2"), "global")


class ChildDoesNotPersist(unittest.TestCase):
    """A verifier child kept its history in memory but wrote no session row, so
    it never shows up in /resume."""

    def _stub(self, is_child):
        class Stub:
            _remember_turn = app_mod.Repl._remember_turn

        s = Stub()
        s.history = []
        s._pct_cache = None
        s._is_child = is_child
        s._session_id = None
        s._scope = "proj"
        return s

    def test_a_child_appends_history_but_no_session(self):
        s = self._stub(is_child=True)
        s._remember_turn(Message("user", "verify this"))
        self.assertEqual(len(s.history), 1)
        self.assertIsNone(s._session_id)


if __name__ == "__main__":
    unittest.main()
