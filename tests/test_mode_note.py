"""The mode-change note, and the change that never happened."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.core.session import Session  # noqa: E402
from yvsai.tools import permissions  # noqa: E402


class _S:
    """Just the mode preamble, off a bare object."""

    _plan_note = Session._plan_note

    def __init__(self):
        self._plan_briefed = False
        self._plan_go = False
        self._plan_rejected = None
        Session._seed_mode(self)


class AFreshSessionAnnouncesNothing(unittest.TestCase):
    def setUp(self):
        self.prev = permissions.approvals.session_mode
        self.addCleanup(
            setattr, permissions.approvals, "session_mode", self.prev
        )

    def test_the_first_turn_of_a_stock_install_is_quiet(self):
        # The reported bug, in the order it really happens
        permissions.approvals.session_mode = "manual"
        s = _S()
        permissions.approvals.session_mode = "yolo"
        self.assertEqual(s._plan_note(), "")

    def test_the_first_turn_in_manual_is_quiet_too(self):
        # The control. A baseline that silenced everything would pass
        # the test above for the wrong reason.
        permissions.approvals.session_mode = "yolo"
        s = _S()
        permissions.approvals.session_mode = "manual"
        self.assertEqual(s._plan_note(), "")


class ARealChangeIsStillAnnounced(unittest.TestCase):
    """The note exists for a reason and has to keep working."""

    def setUp(self):
        self.prev = permissions.approvals.session_mode
        self.addCleanup(
            setattr, permissions.approvals, "session_mode", self.prev
        )

    def first_turn(self, mode):
        permissions.approvals.session_mode = mode
        s = _S()
        s._plan_note()  # the turn that establishes the baseline
        return s

    def test_a_change_after_the_first_turn_is_told(self):
        s = self.first_turn("manual")
        permissions.approvals.session_mode = "yolo"
        self.assertIn("yolo", s._plan_note())

    def test_and_the_other_direction(self):
        s = self.first_turn("yolo")
        permissions.approvals.session_mode = "manual"
        self.assertIn("manual", s._plan_note())

    def test_it_is_said_once_and_not_every_turn_after(self):
        s = self.first_turn("manual")
        permissions.approvals.session_mode = "yolo"
        s._plan_note()
        self.assertEqual(s._plan_note(), "")


if __name__ == "__main__":
    unittest.main()
