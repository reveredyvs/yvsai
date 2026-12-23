"""The hints the bash tool's error path adds are about THIS tool."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.core import recovery  # noqa: E402


class TheShellIsAShell(unittest.TestCase):
    def test_a_pipe_that_failed_is_not_told_to_find_a_shell(self):
        out = recovery.enrich(
            "cat notes.txt | sort | uniq -c",
            "error: exit 1\nsort: cannot read: notes.txt",
        )
        self.assertNotIn("not a shell", out)
        self.assertNotIn("bash -lc", out)

    def test_nor_a_redirect(self):
        out = recovery.enrich(
            "make build > out.txt", "error: exit 3\nsomething odd happened"
        )
        self.assertNotIn("not a shell", out)
        self.assertNotIn("bash -lc", out)

    def test_nor_a_glob(self):
        out = recovery.enrich("ls *.nothing", "error: exit 2\nls: no match")
        self.assertNotIn("not expanded", out)
        self.assertNotIn("bash -lc", out)

    def test_the_hints_that_are_about_this_tool_still_fire(self):
        # The control: a real hint keyed to a real error is unchanged.
        out = recovery.enrich("frobnicate x", "frobnicate: command not found")
        self.assertIn("hint", out.lower())
