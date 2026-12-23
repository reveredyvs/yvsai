"""Shift+Tab cycles the permission mode, and does so without a fault."""

from __future__ import annotations

import io
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace as NS

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))


class ShiftTab(unittest.TestCase):
    def setUp(self):
        from yvsai.tools import permissions
        from yvsai.ui import render, theme

        self.buf = io.StringIO()
        self.addCleanup(render.set_sink, render._sink)
        render.set_sink(self.buf)
        self.t = theme.get("fool")
        self.appr = permissions.approvals
        self.was = (self.appr.session_mode, self.appr.session_yolo)
        self.addCleanup(self._restore)

    def _restore(self):
        self.appr.session_mode, self.appr.session_yolo = self.was

    def _app(self):
        return NS(t=self.t, screen=None, settings={"think": "off"})

    def test_a_press_moves_the_mode_and_prints_no_fault(self):
        from yvsai.app import Repl
        from yvsai.tools import permissions

        self.appr.session_mode = "yolo"
        app = self._app()
        Repl._cycle_mode(app)
        self.assertEqual(self.appr.session_mode, permissions.next_mode("yolo"))
        self.assertNotIn("TypeError", self.buf.getvalue())
        self.assertNotIn("mode:", self.buf.getvalue())

    def test_three_presses_come_back_round(self):
        from yvsai.app import Repl
        from yvsai.tools import permissions

        self.appr.session_mode = permissions.MODES[0]
        app = self._app()
        for _ in permissions.MODES:
            Repl._cycle_mode(app)
        self.assertEqual(self.appr.session_mode, permissions.MODES[0])


if __name__ == "__main__":
    unittest.main()
