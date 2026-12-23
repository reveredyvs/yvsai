"""Plan mode and a reading agent refuse an attested call before its card."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path
from types import SimpleNamespace as NS

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.core.session import Session  # noqa: E402
from yvsai.tools import permissions  # noqa: E402
from yvsai.tools.registry import registry  # noqa: E402


def _tools():
    from yvsai.tools.cron import InstallTimer
    from yvsai.tools.feedback_tool import FeedbackSend
    from yvsai.tools.skill_tools import SkillInstall

    return {
        "feedback_send": (FeedbackSend(), {"text": "the band shears"}),
        "install_timer": (InstallTimer(), {"name": "nightly"}),
        "skill_install": (SkillInstall(), {"source": "owner/repo"}),
    }


class _Gate(unittest.TestCase):
    def setUp(self):
        for f in ("session_yolo", "session_mode", "read_role"):
            self.addCleanup(
                setattr,
                permissions.approvals,
                f,
                getattr(permissions.approvals, f),
            )
        permissions.approvals.session_yolo = True
        permissions.approvals.session_mode = "yolo"

    def ask(self, name):
        tool, args = _tools()[name]
        had = registry.tools.get(name)
        registry.tools[name] = tool
        self.addCleanup(
            lambda: (
                registry.tools.pop(name, None)
                if had is None
                else registry.tools.__setitem__(name, had)
            )
        )
        cards, unready = [], []
        tool.unready = lambda a: unready.append(a) or ""
        got = Session._call_permitted(
            NS(
                approval_prompt=lambda *a, **k: cards.append(a) or "once",
                _card_preview=lambda *a: {},
            ),
            name,
            tool.header(args),
            args=args,
        )
        return got, cards, unready


class InPlanMode(_Gate):
    def test_two_attested_tools_are_refused_with_no_card(self):
        permissions.approvals.session_mode = "plan"
        for name in ("feedback_send", "install_timer", "skill_install"):
            with self.subTest(tool=name):
                (ok, why, route), cards, unready = self.ask(name)
                self.assertFalse(ok)
                self.assertEqual(why, permissions.PLAN_TOOL_MESSAGE)
                self.assertEqual(route, "")
                self.assertEqual(cards, [])
                # Nothing put together for a card that will not
                # be put.
                self.assertEqual(unready, [])


class InAReadingAgent(_Gate):
    def test_two_attested_tools_are_refused_with_no_card(self):
        permissions.approvals.read_role = True
        for name in ("feedback_send", "install_timer"):
            with self.subTest(tool=name):
                (ok, why, _route), cards, _ = self.ask(name)
                self.assertFalse(ok)
                self.assertEqual(why, permissions.READ_TOOL_MESSAGE)
                self.assertEqual(cards, [])


class OtherwiseTheCardIsPut(_Gate):
    def test_under_yolo_the_attested_card_still_goes_up(self):
        # The control: the tier is not switched off by the new check.
        (ok, _why, _route), cards, _ = self.ask("install_timer")
        self.assertTrue(ok)
        self.assertEqual(len(cards), 1)


if __name__ == "__main__":
    unittest.main()
