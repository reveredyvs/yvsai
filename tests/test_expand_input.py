"""What the user sends reaches the model as they wrote it."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest import mock

from yvsai.app import Repl


def expand(text: str) -> str:
    app = NS(t=None)
    with mock.patch("yvsai.app.render.info"):
        return Repl.expand_input(app, text)


class TheWhitespaceIsKept(unittest.TestCase):
    def test_lines_and_indentation_survive(self):
        code = "def f():\n\treturn 1\n\n    x  =  2\n"
        self.assertEqual(expand(f"fix this:\n{code}"), f"fix this:\n{code}")

    def test_a_plain_line_is_untouched(self):
        self.assertEqual(expand("just  two  spaces"), "just  two  spaces")


class AnAtPathStillInlines(unittest.TestCase):
    def test_the_file_is_inlined_where_it_was_named(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "notes.txt"
            p.write_text("the body")
            got = expand(f"look at @{p}\nand then\n  more")
        self.assertIn(f"--- {p} ---\nthe body\n--- end ---", got)
        self.assertTrue(got.startswith("look at "))
        self.assertTrue(got.endswith("\nand then\n  more"))

    def test_an_at_that_names_no_file_is_left(self):
        self.assertEqual(expand("ping @nobody\n here"), "ping @nobody\n here")

    def test_an_address_is_not_a_path(self):
        self.assertEqual(expand("mail a@b.c now"), "mail a@b.c now")


if __name__ == "__main__":
    unittest.main()
