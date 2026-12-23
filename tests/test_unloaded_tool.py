"""Calling a tool that exists but has not been loaded yet."""

from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
os.environ.setdefault("YVSAI_HOME", "/tmp/yvsai-test-home")

NAME = "sequential-thinking__sequentialthinking"


class _FakeTool:
    def __init__(self, name):
        self.name = name
        self.server = name.split("__")[0]


class WhenTheToolIsRealButNotLoaded(unittest.TestCase):
    def setUp(self):
        from yvsai.mcp.manager import manager as mgr

        self.mgr = mgr
        self._real = self.mgr.all_tools
        self.mgr.all_tools = lambda: [_FakeTool(NAME)]
        self.addCleanup(setattr, self.mgr, "all_tools", self._real)

    def _said(self) -> str:
        from yvsai.tools.registry import registry

        return registry.dispatch(NAME, {})

    def test_it_does_not_say_the_tool_does_not_exist(self):
        """Saying otherwise is the whole bug."""
        self.assertNotIn("no tool named", self._said())

    def test_it_names_the_way_out(self):
        self.assertIn("tool_search", self._said())

    def test_it_gives_the_exact_name_to_pass(self):
        """'Call tool_search' with no argument is a second guess to make."""
        self.assertIn(NAME, self._said())

    def test_it_says_to_call_again_afterwards(self):
        low = self._said().lower()
        self.assertTrue("again" in low or "retry" in low)

    def test_it_is_still_marked_as_a_failure(self):
        """The call did not happen."""
        self.assertTrue(self._said().lstrip().lower().startswith("error"))


class WhenItReallyIsNotThere(unittest.TestCase):
    def setUp(self):
        from yvsai.mcp.manager import manager as mgr

        self.mgr = mgr
        real = self.mgr.all_tools
        self.mgr.all_tools = list
        self.addCleanup(setattr, self.mgr, "all_tools", real)

    def test_it_says_so_plainly(self):
        from yvsai.tools.registry import registry

        self.assertIn("no tool named", registry.dispatch("wibble", {}))

    def test_a_near_miss_gets_a_suggestion(self):
        """A separator typed wrong is not a missing tool."""
        from yvsai.tools.registry import registry

        registry.tools.setdefault("read_file", object())
        said = registry.dispatch("read_fil", {})
        self.assertIn("read_file", said)


class TheRemedyClearsTheRepeatGuard(unittest.TestCase):
    def test_the_message_names_the_tool_to_load(self):
        from yvsai.core.harness import guard_tool

        said = (
            f"error: {NAME} is not loaded yet. Call "
            f'tool_search(names=["{NAME}"]) first'
        )
        self.assertEqual(guard_tool(said), NAME)

    def test_an_unrelated_error_names_nothing(self):
        from yvsai.core.harness import guard_tool

        self.assertEqual(guard_tool("error: exit 1"), "")

    def test_once_loaded_the_charge_is_dropped(self):
        from yvsai.core.harness import clear_satisfied
        from yvsai.tools.registry import registry

        seen = {"k": 1}
        guarded = {"k": f"tool:{NAME}"}
        registry.tools[NAME] = object()
        self.addCleanup(registry.tools.pop, NAME, None)
        clear_satisfied(seen, guarded)
        self.assertEqual(seen, {})
        self.assertEqual(guarded, {})

    def test_while_it_is_still_missing_the_charge_stands(self):
        from yvsai.core.harness import clear_satisfied
        from yvsai.tools.registry import registry

        registry.tools.pop(NAME, None)
        seen = {"k": 1}
        guarded = {"k": f"tool:{NAME}"}
        clear_satisfied(seen, guarded)
        self.assertEqual(seen, {"k": 1})

    def test_a_path_guard_still_works(self):
        """The file case is the one this mechanism was built for."""
        from yvsai.core.harness import clear_satisfied

        seen = {"k": 1}
        guarded = {"k": "/definitely/not/here/at/all.txt"}
        clear_satisfied(seen, guarded)
        self.assertIn("k", seen)


if __name__ == "__main__":
    unittest.main()
