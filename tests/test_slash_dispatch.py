"""A line that starts with a slash is not always a command."""

from __future__ import annotations

import io
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai import commands  # noqa: E402


class WhatIsACommand(unittest.TestCase):
    def test_a_word_with_a_second_slash_is_a_path(self):
        self.assertFalse(
            commands.is_command("/home/sam/Downloads/some model.gguf")
        )

    def test_an_existing_path_is_a_path(self):
        # /tmp exists on every box the suite runs on and is no command.
        self.assertFalse(commands.is_command("/tmp"))

    def test_commands_and_typos_are_commands(self):
        for line in ("/help", "/mcp off newsfetch", "/rewiind", "/Model 0"):
            with self.subTest(line=line):
                self.assertTrue(commands.is_command(line))

    def test_plain_text_is_not(self):
        self.assertFalse(commands.is_command("hello /help"))


class TheErrorKeepsYourSpelling(unittest.TestCase):
    def setUp(self):
        commands.load()  # the suggestion pool is the registry

    def test_unknown_command_is_echoed_as_typed(self):
        from yvsai import app as A
        from yvsai.ui import render as R
        from yvsai.ui import theme

        class Stub:
            t = theme.get("fool")

        buf = io.StringIO()
        prev = R._sink
        R.set_sink(buf)
        try:
            A.Repl.cmd(Stub(), "/Rewiind")
        finally:
            R.set_sink(prev)
        out = buf.getvalue()
        self.assertIn("/Rewiind", out)
        self.assertNotIn("/rewiind ", out)
        self.assertIn("/rewind", out)  # the suggestion still lands


if __name__ == "__main__":
    unittest.main()
