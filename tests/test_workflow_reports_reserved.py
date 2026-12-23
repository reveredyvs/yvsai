"""A workflow's agents report to the workflow, never to the conversation."""

from __future__ import annotations

import os
import tempfile
import unittest


class TheDrainLeavesAReservedSender(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        old = os.environ.get("YVSAI_HOME")
        os.environ["YVSAI_HOME"] = self.tmp.name
        self.addCleanup(os.environ.__setitem__, "YVSAI_HOME", old or "")
        from yvsai.core import agents

        self.a = agents
        self.root = agents.create(goal="root", depth=0, parent=None)
        self.kid = agents.create(goal="kid", depth=1, parent=self.root.id)
        self.other = agents.create(goal="other", depth=1, parent=self.root.id)

    def test_reserved_reports_wait_for_the_workflow(self):
        a = self.a
        a.reserve(self.kid.id)
        self.addCleanup(a.unreserve, self.kid.id)
        a.send(self.kid.id, self.root.id, "the fact about apples")
        a.send(self.other.id, self.root.id, "an ordinary report")
        drained = a.take_inbox(self.root.id)
        self.assertEqual([r["from"] for r in drained], [self.other.id])
        got = a.take_from(self.root.id, [self.kid.id])
        self.assertEqual([r["text"] for r in got], ["the fact about apples"])

    def test_released_reports_drain_as_before(self):
        a = self.a
        a.reserve(self.kid.id)
        a.unreserve(self.kid.id)
        a.send(self.kid.id, self.root.id, "late")
        self.assertEqual(len(a.take_inbox(self.root.id)), 1)


class TheHostReservesItsAgents(unittest.TestCase):
    def test_spawn_reserves_and_the_end_releases(self):
        import inspect

        from yvsai.core import workflow_agents as wa

        src = inspect.getsource(wa.SubagentHost)
        self.assertIn("agents.reserve(", src)
        self.assertIn("agents.unreserve(", src)


if __name__ == "__main__":
    unittest.main()
