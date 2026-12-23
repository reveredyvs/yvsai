"""The workflow fence reads the Node it runs, wherever Node is installed."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from yvsai.core import sandbox, workflow_runs as wr


class TheFenceReadsNode(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        home = Path(self.tmp.name) / "home" / ".local" / "share" / "fnm"
        self.bin = home / "node-versions" / "v26" / "installation" / "bin"
        self.bin.mkdir(parents=True)
        self.node = self.bin / "node"
        self.node.write_text("")
        os.chmod(self.node, 0o755)

    def test_a_node_under_the_home_is_no_problem(self):
        with (
            mock.patch.object(sandbox, "bwrap_available", lambda: True),
            mock.patch.object(sandbox, "read_roots", lambda: ["/usr"]),
            mock.patch.object(sandbox, "self_paths", lambda: []),
        ):
            self.assertEqual(wr.strict_problem(str(self.node)), "")

    def test_the_launch_binds_nodes_own_folder_and_no_more(self):
        seen = {}

        def wrap(argv, mode, roots, delegation=None, profile=None, **kw):
            seen["profile"] = profile
            return list(argv)

        with mock.patch.object(sandbox, "wrap", wrap):
            launch = wr.strict_launch(
                Path(self.tmp.name) / "scratch", node=str(self.node)
            )
            launch([str(self.node), "-e", "1"])
        reads = seen["profile"].reads
        self.assertIn(str(self.bin), reads)
        for r in reads:
            self.assertTrue(
                r == str(self.bin)
                or r.startswith(str(self.bin) + "/")
                or not r.startswith(self.tmp.name),
                r,
            )
        self.assertTrue(seen["profile"].no_network)

    def test_no_bwrap_is_still_a_problem(self):
        with mock.patch.object(sandbox, "bwrap_available", lambda: False):
            self.assertIn("bubblewrap", wr.strict_problem(str(self.node)))


class TheVerbFitsItsColumn(unittest.TestCase):
    def test_seven_cells(self):
        from yvsai.tools.workflow_tool import WorkflowRun

        self.assertLessEqual(len(WorkflowRun.display), 7)


if __name__ == "__main__":
    unittest.main()
