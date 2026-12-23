"""`/goal <aim>` starts the work, in the real program."""

from __future__ import annotations

import pty
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tests"))

from pty_screen import HAVE_PYTE, Driver  # noqa: E402
from test_app_end_to_end import SEEN  # noqa: E402


def _text(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return " ".join(
            str(p.get("text", "")) for p in content if isinstance(p, dict)
        )
    return ""


@unittest.skipUnless(
    hasattr(pty, "fork") and HAVE_PYTE, "needs a pty and pyte"
)
class TheGoalAloneStartsATurn(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with Driver(cols=120, rows=40) as d:
            cls.frames = d.run(
                [("goal", b"/goal create snake game 3\r", 40.0, "pong")]
            )
        cls.turns = [
            s["body"]
            for s in SEEN
            if s.get("path", "").endswith("chat/completions")
            and any(
                "create snake game 3" in _text(m.get("content"))
                and 'kind="goal_set"' in _text(m.get("content"))
                for m in s["body"].get("messages", [])
                if m.get("role") == "user"
            )
        ]

    def test_the_model_was_asked(self):
        self.assertTrue(self.turns, "no request carried the goal turn")

    def test_the_request_carries_the_aim_above_it(self):
        system = " ".join(
            _text(m.get("content"))
            for m in self.turns[0].get("messages", [])
            if m.get("role") == "system"
        )
        self.assertIn("AIM: create snake game 3", system)

    def test_the_answer_is_on_screen(self):
        self.assertTrue(any("pong" in r for r in self.frames["goal"]))

    def test_no_user_line_is_drawn_for_it(self):
        """The `/goal` line and its receipt are the echo; the turn it starts
        draws no user line of its own."""
        from yvsai.ui import sidebar

        body = 120 - sidebar.full_width(120)
        rows = [
            r[:body]
            for r in self.frames["goal"]
            if "create snake game 3" in r[:body]
        ]
        self.assertEqual(len(rows), 1, rows)
        self.assertIn("goal set", rows[0])
        col = [r[body:] for r in self.frames["goal"]]
        self.assertTrue(any("Goal" in r for r in col), col)
        self.assertTrue(any("create snake game" in r for r in col), col)


if __name__ == "__main__":
    unittest.main()


@unittest.skipUnless(
    hasattr(pty, "fork") and HAVE_PYTE, "needs a pty and pyte"
)
class KeepAloneStartsATurn(unittest.TestCase):
    """`/goal keep` on the goal offered at boot, in the real program."""

    @classmethod
    def setUpClass(cls):
        import json
        import os
        import time

        scope = "/home/someone/snake-pty"
        prev = os.environ.get("YVSAI_SCOPE")
        os.environ["YVSAI_SCOPE"] = scope
        try:
            d = Driver(cols=120, rows=40)
            Path(d.home, "goals.json").write_text(
                json.dumps(
                    {
                        "session/41": {
                            "open": {
                                "text": "ship snake v3",
                                "by": "model",
                                "at": time.time() - 3 * 86400,
                                "project": scope,
                            },
                            "done": [],
                        }
                    }
                )
            )
            with d:
                cls.frames = d.run(
                    [
                        ("boot", b"", 0.5),
                        ("keep", b"/goal keep\r", 40.0, "pong"),
                    ]
                )
        finally:
            if prev is None:
                os.environ.pop("YVSAI_SCOPE", None)
            else:
                os.environ["YVSAI_SCOPE"] = prev
        cls.turns = [
            s["body"]
            for s in SEEN
            if s.get("path", "").endswith("chat/completions")
            and any(
                'kind="goal_kept"' in _text(m.get("content"))
                for m in s["body"].get("messages", [])
                if m.get("role") == "user"
            )
        ]

    def test_it_was_offered_at_boot(self):
        self.assertTrue(
            any("ship snake v3" in r for r in self.frames["boot"]),
            self.frames["boot"],
        )

    def test_the_model_was_asked_with_the_aim_above_it(self):
        self.assertTrue(self.turns, "no request carried the kept goal")
        system = " ".join(
            _text(m.get("content"))
            for m in self.turns[0].get("messages", [])
            if m.get("role") == "system"
        )
        self.assertIn("AIM: ship snake v3", system)

    def test_the_answer_is_on_screen(self):
        self.assertTrue(any("pong" in r for r in self.frames["keep"]))
