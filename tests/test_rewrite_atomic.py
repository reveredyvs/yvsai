"""rewrite_history is one transaction, or a crash leaves a session empty."""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))


class ACrashMidRewriteKeepsTheConversation(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        prev = os.environ.get("YVSAI_HOME")
        os.environ["YVSAI_HOME"] = self.tmp.name
        self.addCleanup(
            lambda: (
                os.environ.__setitem__("YVSAI_HOME", prev)
                if prev
                else os.environ.pop("YVSAI_HOME", None)
            )
        )
        import importlib

        from yvsai.store import db as db_mod

        importlib.reload(db_mod)
        self.db = db_mod.db()
        self.sid = self.db.new_session("m", {})
        for i in range(4):
            self.db.add_message(self.sid, i, "user", f"turn {i}")

    def test_the_old_rows_are_still_live_after_a_failed_rewrite(self):
        from yvsai.core.client import Message

        calls = {"n": 0}
        real = self.db.add_message

        def boom(*a, **kw):
            calls["n"] += 1
            if calls["n"] == 2:
                raise RuntimeError("disk full mid-rewrite")
            return real(*a, **kw)

        self.db.add_message = boom
        with self.assertRaises(RuntimeError):
            self.db.rewrite_history(
                self.sid, [Message("user", "summary"), Message("user", "x")]
            )
        # Taken off the instance, not set back on it.
        del self.db.add_message
        live = [m["content"] for m in self.db.load_messages(self.sid)]
        self.assertEqual(live, [f"turn {i}" for i in range(4)])
