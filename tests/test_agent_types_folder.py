from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path

from yvsai import paths


class _Home(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        old = os.environ.get("YVSAI_HOME")
        os.environ["YVSAI_HOME"] = self.tmp.name
        self.addCleanup(os.environ.__setitem__, "YVSAI_HOME", old or "")
        self.home = Path(self.tmp.name)


class TheFolders(_Home):
    def test_types_are_in_agents(self):
        self.assertEqual(paths.agent_types_dir(), self.home / "agents")

    def test_the_tree_and_its_roots_are_elsewhere(self):
        tree = paths.unscoped_agents_dir()
        self.assertEqual(tree, self.home / "cache" / "agent-trees")
        self.assertEqual(paths.agent_roots_file().parent, tree)
        self.assertNotEqual(tree, paths.agent_types_dir())


class TheMove(_Home):
    def test_old_types_and_old_trees_are_moved(self):
        old_types = self.home / "agent-types"
        old_types.mkdir()
        (old_types / "auditor.md").write_text("mine")
        agents = self.home / "agents"
        (agents / "kid1").mkdir(parents=True)
        (agents / "kid1" / "spec.json").write_text("{}")
        (agents / "roots.json").write_text("{}")
        moved = paths.move_agent_folders()
        self.assertTrue(moved)
        self.assertEqual((agents / "auditor.md").read_text(), "mine")
        self.assertFalse(old_types.exists())
        tree = paths.unscoped_agents_dir()
        self.assertTrue((tree / "kid1" / "spec.json").is_file())
        self.assertTrue((tree / "roots.json").is_file())
        self.assertEqual(
            sorted(p.name for p in agents.iterdir()), ["auditor.md"]
        )

    def test_a_type_already_there_is_kept(self):
        (self.home / "agent-types").mkdir()
        (self.home / "agent-types" / "a.md").write_text("old")
        (self.home / "agents").mkdir()
        (self.home / "agents" / "a.md").write_text("new")
        paths.move_agent_folders()
        self.assertEqual((self.home / "agents" / "a.md").read_text(), "new")
        self.assertEqual(
            (self.home / "agent-types" / "a.md").read_text(), "old"
        )

    def test_nothing_to_move_says_nothing(self):
        self.assertEqual(paths.move_agent_folders(), [])
        self.assertEqual(paths.move_agent_folders(), [])

    def test_boot_moves_them(self):
        import inspect

        from yvsai.app import Repl

        self.assertIn("move_agent_folders", inspect.getsource(Repl))


class TheGuardSaysTypes(_Home):
    def test_a_write_into_agents_is_told_it_is_the_types_folder(self):
        from yvsai.tools.permissions import approvals

        self.addCleanup(
            setattr, approvals, "session_yolo", approvals.session_yolo
        )
        approvals.session_yolo = True
        f = paths.agent_types_dir() / "x.md"
        text = str(approvals.check(f"cp /tmp/x {f}").reason)
        self.assertIn("agent types", text)
        self.assertNotIn("agent tree", text)


if __name__ == "__main__":
    unittest.main()
