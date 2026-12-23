"""The model is told which mode it is in, standing, not on change."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.core.session import Session  # noqa: E402
from yvsai.tools import permissions  # noqa: E402


class _Env(unittest.TestCase):
    def setUp(self):
        self.prev = permissions.approvals.session_mode
        self.addCleanup(
            setattr, permissions.approvals, "session_mode", self.prev
        )
        self.s = Session()

    def block(self, mode: str) -> str:
        permissions.approvals.session_mode = mode
        return self.s._env_block()


class TheModeIsInTheBlock(_Env):
    def test_yolo(self):
        self.assertIn("yolo", self.block("yolo"))

    def test_manual(self):
        self.assertIn("manual", self.block("manual"))

    def test_plan(self):
        self.assertIn("plan", self.block("plan"))

    def test_it_says_what_the_mode_means(self):
        # A bare noun is a word the model has to already know. The line
        # says what follows from it, which is the part that changes
        # what it should do.
        self.assertIn("without asking", self.block("yolo"))
        self.assertIn("asks", self.block("manual"))

    def test_the_modes_read_differently(self):
        # The control.
        yolo, manual = self.block("yolo"), self.block("manual")
        self.assertNotEqual(yolo, manual)

    def test_an_unknown_mode_does_not_invent_one(self):
        # The setting is coerced at load and `boot` falls back to the
        # default, so this should be unreachable. Say the name, claim
        # nothing about what it does.
        got = self.block("something-else")
        self.assertIn("something-else", got)
        self.assertNotIn("without asking", got)


class ItIsStillFrozen(_Env):
    def test_two_builds_at_one_mode_are_identical(self):
        self.assertEqual(self.block("yolo"), self.block("yolo"))

    def test_it_moves_when_the_mode_moves(self):
        # The other half: a block that never changed would be stale the
        # moment somebody typed /mode, which is worse than not being
        # there
        self.assertNotEqual(self.block("yolo"), self.block("manual"))


class TheChangeNoteStillFires(_Env):
    """Belt and braces, and they say different things."""

    def test_a_change_is_still_announced(self):
        s = Session()
        permissions.approvals.session_mode = "manual"
        s._plan_note()  # the turn that establishes the baseline
        permissions.approvals.session_mode = "yolo"
        self.assertIn("yolo", s._plan_note())

    def test_and_the_first_turn_is_still_quiet(self):
        permissions.approvals.session_mode = "yolo"
        self.assertEqual(Session()._plan_note(), "")


if __name__ == "__main__":
    unittest.main()
