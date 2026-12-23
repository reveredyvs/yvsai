"""Where the pages memory lives on disk."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path

from yvsai import paths


class MemoryDirs(unittest.TestCase):
    def setUp(self):
        self._prev = os.environ.get("YVSAI_HOME")
        self.home = Path(tempfile.mkdtemp(prefix="yvsai-home-"))
        os.environ["YVSAI_HOME"] = str(self.home)
        self.addCleanup(self._restore)

    def _restore(self):
        if self._prev is None:
            os.environ["YVSAI_HOME"] = ""  # sandbox forbids a real unset
        else:
            os.environ["YVSAI_HOME"] = self._prev

    def test_global_memory_dir_is_under_home(self):
        self.assertEqual(paths.global_memory_dir(), self.home / "memory")

    def test_project_memory_dir_is_keyed_and_sanitized(self):
        d = paths.project_memory_dir("github.com/you/yvsai")
        self.assertEqual(
            d, self.home / "projects" / "github.com-you-yvsai" / "memory"
        )

    def test_project_memory_dir_sanitizes_an_abs_path_scope(self):
        d = paths.project_memory_dir("/home/sam/yvsai")
        self.assertTrue(str(d).startswith(str(self.home / "projects")))
        self.assertNotIn("/home/sam", d.name)

    def test_index_file_sits_beside_the_project_store(self):
        self.assertEqual(
            paths.memory_index_file("x"),
            paths.project_memory_dir("x").parent / "index.db",
        )


if __name__ == "__main__":
    unittest.main()


class TheFlatStoreFolderIsGone(unittest.TestCase):
    """On this machine the folder sat empty beside `memory/`, one character
    apart, for two weeks."""

    def setUp(self):
        self._prev = os.environ.get("YVSAI_HOME")
        self.home = Path(tempfile.mkdtemp(prefix="yvsai-home-"))
        os.environ["YVSAI_HOME"] = str(self.home)
        self.addCleanup(self._restore)

    def _restore(self):
        if self._prev is None:
            os.environ["YVSAI_HOME"] = ""
        else:
            os.environ["YVSAI_HOME"] = self._prev

    def test_no_helper_names_it(self):
        self.assertFalse(hasattr(paths, "memories_dir"))

    def test_boot_does_not_create_it(self):
        paths.ensure()
        self.assertFalse((self.home / "memories").exists())
        self.assertTrue(self.home.exists())

    def test_config_does_not_list_it(self):
        labels = {label for label, _ in paths.describe()}
        self.assertNotIn("memories", labels)
        self.assertIn("memory pages", labels)
