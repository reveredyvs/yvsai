"""The palette is the one command list; tab completion is for paths."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as NS

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from prompt_toolkit.document import Document  # noqa: E402

from yvsai import app as A  # noqa: E402


class _Completer(unittest.TestCase):
    def setUp(self):
        self.completer = A.Repl._make_completer(NS(settings={}, models=[]))

    def complete(self, text):
        doc = Document(text, len(text))
        return list(self.completer.get_completions(doc, None))


class SlashIsNotCompleted(_Completer):
    def test_a_command_prefix_yields_nothing(self):
        self.assertEqual(self.complete("/mo"), [])

    def test_a_set_parameter_yields_nothing(self):
        self.assertEqual(self.complete("/set temp"), [])

    def test_a_skin_yields_nothing(self):
        self.assertEqual(self.complete("/skin mo"), [])


class PathsStillAre(_Completer):
    def test_an_at_path_completes(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        (Path(tmp.name) / "notes.md").write_text("x")
        got = self.complete(f"read @{tmp.name}/no")
        self.assertTrue(got, "the @path completer must survive")
        self.assertTrue(any(c.text.endswith("notes.md") for c in got))


if __name__ == "__main__":
    unittest.main()
