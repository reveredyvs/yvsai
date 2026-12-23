"""The model can stop a running workflow and clear a finished one."""

from __future__ import annotations

import unittest

from yvsai.core import workflow_runs as wr
from yvsai.tools.workflow_tool import WorkflowStop


class _Live:
    def __init__(self):
        self.why = ""

    def stop(self, why):
        self.why = why


class TheTool(unittest.TestCase):
    def setUp(self):
        saved = dict(wr._runs)
        self.addCleanup(lambda: (wr._runs.clear(), wr._runs.update(saved)))
        wr._runs.clear()
        self.live = _Live()
        wr._runs["wrun1"] = wr.Run(id="wrun1", name="scan", kind="inline")
        wr._runs["wrun1"]._run = self.live
        wr._runs["wdone"] = wr.Run(
            id="wdone", name="old", kind="inline", state="done"
        )
        wr._runs["wfail"] = wr.Run(
            id="wfail", name="bad", kind="inline", state="failed"
        )

    def test_a_running_run_is_stopped(self):
        out = WorkflowStop().run(run="wrun1")
        self.assertEqual(self.live.why, "stopped")
        self.assertIn("stopped", out)
        self.assertIn("wrun1", wr._runs)

    def test_a_finished_run_is_cleared(self):
        out = WorkflowStop().run(run="wdone")
        self.assertNotIn("wdone", wr._runs)
        self.assertIn("cleared", out.lower())

    def test_finished_clears_every_ended_run_and_no_running_one(self):
        WorkflowStop().run(run="finished")
        self.assertEqual(set(wr._runs), {"wrun1"})
        self.assertEqual(self.live.why, "")

    def test_an_unknown_run_is_an_error_naming_the_runs(self):
        out = WorkflowStop().run(run="nope")
        self.assertTrue(out.startswith("error:"), out)
        self.assertIn("wrun1", out)

    def test_it_is_offered_beside_workflow_run(self):
        from yvsai.core import workflow
        from yvsai.tools import agent

        names = {t.name for t in agent.agent_tools(0)}
        if workflow.mode() != "off":
            self.assertIn("workflow_stop", names)
            self.assertIn("workflow_run", names)


if __name__ == "__main__":
    unittest.main()
