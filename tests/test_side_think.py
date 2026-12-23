"""Calls the user never typed may think, with room to."""

from __future__ import annotations

import ast
import unittest
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "src" / "yvsai"


class TheSideLevel(unittest.TestCase):
    def test_it_lets_the_model_think(self):
        from yvsai.core import reasoning

        self.assertIn(reasoning.SIDE_THINK, reasoning.LEVELS)
        self.assertNotIn(reasoning.normalize(reasoning.SIDE_THINK), ("none",))

    def test_the_answer_keeps_its_own_room(self):
        """Thinking spends from the same cap as the answer: the room it is
        given is added, never taken from what the answer needs."""
        from yvsai.core import reasoning

        got = reasoning.side_call(
            {"think": "xhigh", "max_tokens": -1, "top_k": 20},
            1200,
            temperature=0.3,
        )
        self.assertEqual(got["think"], reasoning.SIDE_THINK)
        self.assertEqual(got["max_tokens"], 1200 + reasoning.SIDE_HEADROOM)
        self.assertEqual(got["temperature"], 0.3)
        self.assertEqual(got["top_k"], 20)


class NoCallTurnsThinkingOff(unittest.TestCase):
    """The five callers, read off the source: none of them passes a literal
    `"think": "off"` any more."""

    def test_no_settings_literal_switches_thinking_off(self):
        found = []
        for path in sorted(SRC.rglob("*.py")):
            tree = ast.parse(path.read_text(), filename=str(path))
            for node in ast.walk(tree):
                if not isinstance(node, ast.Dict):
                    continue
                for k, v in zip(node.keys, node.values, strict=True):
                    if (
                        isinstance(k, ast.Constant)
                        and k.value == "think"
                        and isinstance(v, ast.Constant)
                        and str(v.value).lower() in ("off", "none")
                    ):
                        found.append(f"{path.relative_to(SRC)}:{node.lineno}")
        self.assertEqual(found, [])


class TheCheckerAsksForIt(unittest.TestCase):
    def test_the_loop_checker_sends_the_side_level(self):
        import threading
        import types
        from unittest import mock

        from yvsai.core import loopdriver, reasoning

        seen = []

        class Fake:
            def stream_chat(self, messages, settings, tools=None, **kw):
                seen.append(dict(settings))
                return "MET fine", types.SimpleNamespace(reasoning_text=""), []

        app = types.SimpleNamespace(
            settings={"think": "xhigh"},
            remote=None,
            _interrupt=threading.Event(),
        )
        with mock.patch.object(
            loopdriver, "checker_client", lambda _a: (Fake(), None, None)
        ):
            self.assertEqual(loopdriver.check(app, "sys", "claim"), "MET fine")
        self.assertEqual(seen[0]["think"], reasoning.SIDE_THINK)
        self.assertGreaterEqual(
            seen[0]["max_tokens"], 800 + reasoning.SIDE_HEADROOM
        )


if __name__ == "__main__":
    unittest.main()
