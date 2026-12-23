"""A child's proposed memories reach the parent's staging, tagged as the child."""

from __future__ import annotations

import importlib
import tempfile
import unittest
from pathlib import Path

from tests import sandbox_home
from yvsai.tools.pages_tools import PageWrite


class DrainChildSuggestions(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="yvsai-drain-")
        sandbox_home(self, Path(self.tmp))
        import yvsai.core.agents as agents

        importlib.reload(agents)
        self.agents = agents
        PageWrite.pending = []
        self.addCleanup(setattr, PageWrite, "pending", [])

    def test_a_child_suggestion_is_staged_with_the_child_as_source(self):
        parent = self.agents.create("main", depth=0)
        child = self.agents.create("sub", parent=parent.id, depth=1)
        self.agents.write_status(
            child.id, suggested_memories=["prefer terse output"]
        )

        from yvsai.core.parent import drain_child_suggestions

        staged: set = set()
        drain_child_suggestions(parent.id, staged)
        self.assertEqual(len(PageWrite.pending), 1)
        row = PageWrite.pending[0]
        self.assertIn(child.id[:8], row["source"])
        self.assertIn(child.id[:8], row["author"])
        self.assertEqual(PageWrite.pending[0]["kind"], "feedback")

    def test_the_same_suggestion_is_not_staged_twice(self):
        parent = self.agents.create("main", depth=0)
        child = self.agents.create("sub", parent=parent.id, depth=1)
        self.agents.write_status(
            child.id, suggested_memories=["prefer terse output"]
        )
        from yvsai.core.parent import drain_child_suggestions

        staged: set = set()
        drain_child_suggestions(parent.id, staged)
        drain_child_suggestions(parent.id, staged)
        self.assertEqual(len(PageWrite.pending), 1)


if __name__ == "__main__":
    unittest.main()
