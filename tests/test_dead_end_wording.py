"""Two messages that named a dead end without naming the way out of it."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))


class ARepeatedFailureIsDiagnosedBeforeItIsAbandoned(unittest.TestCase):
    def msg(self) -> str:
        from yvsai.tools.permissions import REPEAT_MESSAGE

        return REPEAT_MESSAGE.format(n=3).lower()

    def test_it_still_blocks_and_still_counts(self):
        """The control."""
        from yvsai.tools.permissions import REPEAT_MESSAGE

        self.assertTrue(REPEAT_MESSAGE.startswith("BLOCKED:"))
        self.assertIn("3", REPEAT_MESSAGE.format(n=3))

    def test_it_asks_for_the_error_to_be_read(self):
        self.assertIn("error", self.msg())

    def test_the_other_two_routes_are_still_offered(self):
        m = self.msg()
        self.assertIn("argument", m)
        self.assertIn("different tool", m)

    def test_and_giving_up_is_still_allowed(self):
        self.assertIn("user", self.msg())


class ANamelessCallIsExplained(unittest.TestCase):
    def unknown(self, name: str) -> str:
        from yvsai.tools.registry import registry

        return registry._unknown(name)

    def test_the_blank_name_says_what_causes_it(self):
        out = self.unknown("").lower()
        self.assertIn("data", out)

    def test_it_does_not_list_the_tools(self):
        """The part that would make it worse: a catalogue handed to a model
        that is echoing structured text it read gives it more names to echo."""
        from yvsai.tools.builtin import BUILTIN_TOOLS
        from yvsai.tools.registry import registry

        before = dict(registry.tools)
        for t in BUILTIN_TOOLS:
            registry.add_tool(t)
        self.addCleanup(
            lambda: registry.tools.clear() or registry.tools.update(before)
        )
        out = self.unknown("")
        self.assertLess(
            sum(1 for name in registry.tools if name in out),
            3,
            f"the catalogue is in the error: {out}",
        )

    def test_whitespace_is_the_same_case(self):
        self.assertIn("data", self.unknown("   ").lower())

    def test_a_real_wrong_name_is_unchanged(self):
        """The control."""
        from yvsai.tools.builtin import BUILTIN_TOOLS
        from yvsai.tools.registry import registry

        before = dict(registry.tools)
        for t in BUILTIN_TOOLS:
            registry.add_tool(t)
        self.addCleanup(
            lambda: registry.tools.clear() or registry.tools.update(before)
        )
        out = self.unknown("read_fil")
        self.assertIn("read_file", out)
        self.assertNotIn("data", out.lower())


if __name__ == "__main__":
    unittest.main()
