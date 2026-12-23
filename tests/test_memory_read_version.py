"""A recalled page says which revision it is, and when that moved."""

from __future__ import annotations

import shutil
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.store.memory_pages import Memory  # noqa: E402
from yvsai.tools.pages_tools import PageRead, PageWrite  # noqa: E402


class TheReadCarriesItsRevision(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="yvsai-readv-"))
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)
        self.mem = Memory(
            global_dir=self.dir / "global",
            project_dir=self.dir / "proj",
            index_path=self.dir / "index.db",
            scope="myproj",
        )
        self.addCleanup(self.mem.close)
        self.write = PageWrite(self.mem)
        self.read = PageRead(self.mem)
        self.write.run(
            body="the build needs CUDA 12.1\n\nbecause the driver says so",
            name="cuda",
            kind="project",
            description="what the build needs",
        )

    def test_a_version_line_closes_the_body(self):
        out = self.read.run(name="cuda")
        self.assertTrue(out.startswith("the build needs CUDA 12.1"))
        self.assertIn("version 1", out)
        self.assertIn("saved", out)

    def test_a_second_read_after_a_change_says_it_changed(self):
        self.read.run(name="cuda")
        self.write.run(
            body="the build needs CUDA 12.4\n\nthe driver moved",
            name="cuda",
            kind="project",
            description="what the build needs",
            distinct=True,
        )
        out = self.read.run(name="cuda")
        self.assertIn("version 2", out)
        self.assertIn("changed since you last read it (v1 → v2)", out)

    def test_an_unchanged_second_read_says_nothing_of_the_kind(self):
        self.read.run(name="cuda")
        out = self.read.run(name="cuda")
        self.assertNotIn("changed since", out)


if __name__ == "__main__":
    unittest.main()
