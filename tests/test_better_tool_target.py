"""The `ls` hint is chosen from the target, not the verb."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.store.lessons import better_tool  # noqa: E402


class LsOnAFile(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.d = Path(self.tmp.name)
        self.f = self.d / "notes.md"
        self.f.write_text("x")
        self.tools = {"list_dir", "read_file"}

    def test_a_file_target_gets_no_list_dir_hint(self):
        self.assertIsNone(better_tool(f"ls -l {self.f}", self.tools))

    def test_a_directory_target_still_does(self):
        hit = better_tool(f"ls -l {self.d}", self.tools)
        self.assertIsNotNone(hit)
        self.assertEqual(hit[0], "list_dir")

    def test_bare_ls_still_does(self):
        self.assertEqual(better_tool("ls", self.tools)[0], "list_dir")


if __name__ == "__main__":
    unittest.main()
