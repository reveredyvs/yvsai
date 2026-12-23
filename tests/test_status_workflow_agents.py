"""The status line counts a workflow's agents as the workflow alone."""

from __future__ import annotations

import unittest
from types import SimpleNamespace as NS

from yvsai.core import parent
from yvsai.core import workflow_runs as wr


class TheCountLeavesWorkflowAgentsOut(unittest.TestCase):
    def setUp(self):
        saved = dict(wr._runs)
        self.addCleanup(lambda: (wr._runs.clear(), wr._runs.update(saved)))
        wr._runs.clear()

    def app(self, n):
        return NS(_count_agents=lambda: n)

    def test_only_workflow_agents_count_none(self):
        wr._runs["w1"] = wr.Run(
            id="w1", name="scan", kind="inline", agents_running=2
        )
        self.assertEqual(parent.agents_running(self.app(2)), 0)

    def test_an_agent_of_its_own_still_counts(self):
        wr._runs["w1"] = wr.Run(
            id="w1", name="scan", kind="inline", agents_running=2
        )
        self.assertEqual(parent.agents_running(self.app(3)), 1)

    def test_an_ended_run_takes_nothing_off(self):
        wr._runs["w1"] = wr.Run(
            id="w1",
            name="scan",
            kind="inline",
            state="done",
            agents_running=2,
        )
        self.assertEqual(parent.agents_running(self.app(2)), 2)


if __name__ == "__main__":
    unittest.main()
