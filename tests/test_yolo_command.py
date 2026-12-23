"""Bare /yolo means yolo."""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as NS

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))


class BareYolo(unittest.TestCase):
    def setUp(self):
        prev = os.environ.get("YVSAI_HOME")
        os.environ["YVSAI_HOME"] = tempfile.mkdtemp()
        self.addCleanup(
            lambda: (
                os.environ.__setitem__("YVSAI_HOME", prev)
                if prev
                else os.environ.pop("YVSAI_HOME", None)
            )
        )
        from yvsai.tools import permissions
        from yvsai.ui import theme

        self.appr = permissions.approvals
        self.addCleanup(
            setattr, self.appr, "session_mode", self.appr.session_mode
        )
        self.addCleanup(
            setattr, self.appr, "session_yolo", self.appr.session_yolo
        )
        self.app = NS(t=theme.get("fool"), settings={}, screen=None)

    def test_bare_yolo_turns_it_on(self):
        from yvsai.commands.tools import apply_mode, cmd_yolo

        apply_mode(self.app, "manual")
        cmd_yolo(self.app, "")
        self.assertEqual(self.appr.session_mode, "yolo")

    def test_off_still_turns_it_off(self):
        from yvsai.commands.tools import apply_mode, cmd_yolo

        apply_mode(self.app, "yolo")
        cmd_yolo(self.app, "off")
        self.assertEqual(self.appr.session_mode, "manual")
