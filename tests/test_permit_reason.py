"""Why a call needed no prompt, named rather than implied."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.tools import permissions  # noqa: E402


class _Gate(unittest.TestCase):
    def setUp(self):
        self.ap = permissions.Approvals()
        self.ap.session_mode = "manual"
        self.ap.session_yolo = False
        # A fresh Approvals is not a fresh allowlist: the permanent one
        # is LOADED from disk, and `record_tool(..., "always")` writes
        # it.
        self.ap._tool_permanent.clear()
        self.ap._tool_session.clear()


class EveryRouteIsNamed(_Gate):
    def test_manual_with_nothing_stored_is_not_permitted(self):
        # The baseline: no reason means ask a user.
        self.assertIsNone(self.ap.permit_reason("bash", "ls"))

    def test_yolo(self):
        self.ap.session_mode = "yolo"
        self.ap.session_yolo = True
        self.assertEqual(
            self.ap.permit_reason("bash", "ls"), permissions.BY_YOLO
        )

    def test_the_session_allowlist(self):
        self.ap.record_tool("bash", "ls", "session")
        self.assertEqual(
            self.ap.permit_reason("bash", "ls"), permissions.BY_SESSION
        )

    def test_the_permanent_allowlist(self):
        self.ap.record_tool("bash", "ls", "always")
        self.assertEqual(
            self.ap.permit_reason("bash", "ls"), permissions.BY_ALWAYS
        )

    def test_plan_mode_reads(self):
        self.ap.session_mode = "plan"
        tool = next(iter(permissions.PLAN_READS))
        self.assertEqual(
            self.ap.permit_reason(tool, ""), permissions.BY_PLAN_READ
        )

    def test_they_are_all_different(self):
        # The control. Four names that happened to be one string would
        # pass every test above and tell the model nothing.
        names = {
            permissions.BY_YOLO,
            permissions.BY_SESSION,
            permissions.BY_ALWAYS,
            permissions.BY_PLAN_READ,
            permissions.BY_USER,
        }
        self.assertEqual(len(names), 5)


class TheBoolIsDerivedFromTheReason(_Gate):
    """Two answers to "may this run" is how they come to disagree."""

    def test_check_tool_agrees_with_permit_reason(self):
        cases = []
        self.ap.record_tool("bash", "ls", "session")
        for tool, target in (
            ("bash", "ls"),
            ("bash", "rm -rf /"),
            ("write_file", "/tmp/x"),
            ("read_file", "/tmp/x"),
        ):
            for yolo in (False, True):
                self.ap.session_yolo = yolo
                self.ap.session_mode = "yolo" if yolo else "manual"
                cases.append(
                    (
                        tool,
                        target,
                        yolo,
                        self.ap.check_tool(tool, target),
                        self.ap.permit_reason(tool, target),
                    )
                )
        for tool, target, yolo, ok, why in cases:
            with self.subTest(tool=tool, target=target, yolo=yolo):
                self.assertEqual(ok, why is not None)

    def test_check_tool_is_still_a_bool(self):
        self.ap.session_yolo = True
        self.assertIs(self.ap.check_tool("bash", "ls"), True)
        self.ap.session_yolo = False
        self.assertIs(self.ap.check_tool("bash", "ls"), False)


class TheAttestedTierIsStillAboveTheBypass(_Gate):
    def test_an_attested_act_has_no_reason_even_under_yolo(self):
        self.ap.session_mode = "yolo"
        self.ap.session_yolo = True
        tool = "install_timer"
        self.assertTrue(permissions.attested(tool), "the tier moved")
        self.assertIsNone(self.ap.permit_reason(tool, "unit"))
        self.assertFalse(self.ap.check_tool(tool, "unit"))

    def test_and_an_always_allow_cannot_be_stored_for_it(self):
        self.ap.record_tool("install_timer", "unit", "always")
        self.assertIsNone(self.ap.permit_reason("install_timer", "unit"))


if __name__ == "__main__":
    unittest.main()
