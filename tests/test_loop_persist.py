"""Loop findings persist to the DB and redraw on restart."""

from __future__ import annotations

import unittest
from unittest import mock

from yvsai import app as app_mod
from yvsai.core.client import Message
from yvsai.store.db import db


class DbRoundtrip(unittest.TestCase):
    def test_findings_store_and_load_in_order(self):
        d = db()
        sid = d.new_session("m", {})
        d.add_loop_finding(sid, 3, "Checker (opus) · GAP — x", "gap")
        d.add_loop_finding(sid, 1, "Verifier (ds) · PASS", "ok")
        rows = [(r["pos"], r["text"], r["tone"]) for r in d.loop_findings(sid)]
        # ordered by pos, so replay can interleave them
        self.assertEqual(
            rows,
            [
                (1, "Verifier (ds) · PASS", "ok"),
                (3, "Checker (opus) · GAP — x", "gap"),
            ],
        )

    def test_findings_are_scoped_to_their_session(self):
        d = db()
        a, b = d.new_session("m", {}), d.new_session("m", {})
        d.add_loop_finding(a, 0, "mine", "note")
        self.assertEqual([r["text"] for r in d.loop_findings(b)], [])


class ReplayInterleave(unittest.TestCase):
    def setUp(self):
        self.log: list[str] = []
        subs = {
            "user_line": lambda *a, **k: self.log.append("U"),
            "assistant_open": lambda *a, **k: self.log.append("A"),
            "tool_block": lambda *a, **k: None,
            "meta": lambda *a, **k: None,
            "strip_program_notes": lambda text: text,
            "loop_check": lambda text, t, tone="note": self.log.append(
                f"F:{text}"
            ),
        }
        for name, fn in subs.items():
            p = mock.patch.object(app_mod.render, name, fn)
            p.start()
            self.addCleanup(p.stop)

        class _W:  # StreamWriter stand-in
            def __init__(self, t):
                pass

            def feed(self, x):
                pass

            def finish(self):
                pass

        p = mock.patch.object(app_mod.render, "StreamWriter", _W)
        p.start()
        self.addCleanup(p.stop)

    def test_findings_interleave_by_position(self):
        d = db()
        sid = d.new_session("m", {})
        d.add_loop_finding(sid, 0, "F0", "note")  # before the first message
        d.add_loop_finding(sid, 1, "F1", "gap")  # between the two
        d.add_loop_finding(sid, 2, "F2", "ok")  # after the last

        class Stub:
            _replay = app_mod.Repl._replay

        app = Stub()
        app._session_id = sid
        app.t = None
        app._replay([Message("user", "hi"), Message("assistant", "yo")])
        self.assertEqual(self.log, ["F:F0", "U", "F:F1", "A", "F:F2"])


if __name__ == "__main__":
    unittest.main()
