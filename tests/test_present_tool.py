"""The present_file tool: the model presents a file path to the user."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))


class PresentFile(unittest.TestCase):
    def test_present_file_validates_and_returns_the_path(self):
        from yvsai.tools.present import PresentFile

        tool = PresentFile()
        with tempfile.NamedTemporaryFile(suffix=".png") as f:
            result = tool.run(path=f.name)
        self.assertIn(f.name, result)

    def test_present_file_calls_the_hook(self):
        from yvsai.tools.present import PresentFile

        seen = []
        PresentFile.present_hook = lambda p: seen.append(p)
        try:
            with tempfile.NamedTemporaryFile(suffix=".png") as f:
                PresentFile().run(path=f.name)
        finally:
            PresentFile.present_hook = None
        self.assertEqual(len(seen), 1)

    def test_present_file_rejects_a_missing_path(self):
        from yvsai.tools.present import PresentFile

        result = PresentFile().run(path="/nonexistent/file.png")
        self.assertIn("no such file", result)

    def test_present_file_rejects_a_directory(self):
        from yvsai.tools.present import PresentFile

        with tempfile.TemporaryDirectory() as d:
            result = PresentFile().run(path=d)
        self.assertIn("not a file", result)

    def test_header_is_the_path(self):
        from yvsai.tools.present import PresentFile

        self.assertEqual(
            PresentFile().header({"path": "/a/b.png"}), "/a/b.png"
        )


if __name__ == "__main__":
    unittest.main()


class ItAsksBeforeAFileLeavesTheMachine(unittest.TestCase):
    """`view_media` is gated on exactly this reasoning."""

    def test_present_file_is_gated(self):
        from yvsai.tools.present import PresentFile

        self.assertTrue(PresentFile.dangerous)

    def test_and_its_description_says_so(self):
        from yvsai.tools.present import PresentFile

        self.assertIn("asks", PresentFile.description.lower())
