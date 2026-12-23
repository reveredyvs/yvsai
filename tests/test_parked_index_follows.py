"""A tool parked after the prompt's tool list was taken is listed."""

from __future__ import annotations

import unittest

from yvsai.mcp.manager import Manager
from yvsai.tools.registry import registry


class _Tool:
    def __init__(self, name):
        self.name = name
        self.description = f"does {name}"


class TheListFollowsTheParkedSet(unittest.TestCase):
    def setUp(self):
        parked = dict(registry.parked)
        self.addCleanup(
            lambda: (registry.parked.clear(), registry.parked.update(parked))
        )
        registry.parked.clear()

    def test_a_tool_parked_later_is_listed(self):
        m = Manager.__new__(Manager)
        m._snapshot = None
        m._deferred = False
        m.loaded = set()
        m.all_tools = lambda: []
        registry.parked["first_tool"] = _Tool("first_tool")
        self.assertIn("first_tool", m.index_block())
        registry.parked["workflow_run"] = _Tool("workflow_run")
        self.assertIn("workflow_run", m.index_block())

    def test_an_unmoved_set_keeps_the_same_text(self):
        m = Manager.__new__(Manager)
        m._snapshot = None
        m._deferred = False
        m.loaded = set()
        m.all_tools = lambda: []
        registry.parked["first_tool"] = _Tool("first_tool")
        a = m.index_block()
        calls = []
        real = m._build_block
        m._build_block = lambda: (calls.append(1), real())[1]
        self.assertIs(m.index_block(), a)
        self.assertEqual(calls, [])


if __name__ == "__main__":
    unittest.main()
