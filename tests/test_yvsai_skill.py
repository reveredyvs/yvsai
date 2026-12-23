"""The bundled `yvsai` skill: the program's own manual, which the doctor hands
the model with a report. Written from the README and the program's public
behaviour, so it names no model or vendor, nothing that is not public, and no
command that does not exist.
"""

from __future__ import annotations

import re
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.store import skills  # noqa: E402


def _text() -> str:
    return (skills._seed_source() / "yvsai" / "SKILL.md").read_text()


class TheManual(unittest.TestCase):
    def test_it_reads_as_a_skill(self):
        text = _text()
        self.assertTrue(text.startswith("---\nname: yvsai\n"))
        self.assertRegex(text, r"\ndescription: \"Use when")

    def test_no_model_or_vendor_name(self):
        low = _text().lower()
        for name in (
            "gpt",
            "claude",
            "llama",
            "gemini",
            "mistral",
            "qwen",
            "openai",
            "anthropic",
            "deepseek",
            "openrouter",
        ):
            with self.subTest(name=name):
                self.assertNotIn(name, low)

    def test_nothing_that_is_not_public(self):
        low = _text().lower()
        for word in ("gateway", "claude.md", "invariant", "/home/"):
            with self.subTest(word=word):
                self.assertNotRegex(low, rf"\b{re.escape(word)}\b")

    def test_every_command_it_names_is_one(self):
        import yvsai.commands as C

        C.load()
        named = set(re.findall(r"`/([a-z][a-z-]*)", _text()))
        self.assertIn("doctor", named)
        missing = sorted(w for w in named if C.get(w) is None)
        self.assertEqual(missing, [])

    def test_it_names_the_tool(self):
        self.assertIn("`doctor` tool", _text())


if __name__ == "__main__":
    unittest.main()
