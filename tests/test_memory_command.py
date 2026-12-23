"""/memory: the human view over the pages store."""

from __future__ import annotations

import shutil
import tempfile
import unittest
from pathlib import Path

from yvsai import commands
from yvsai.store.memory_pages import Memory
from yvsai.ui import render as R
from yvsai.ui import theme
from yvsai.ui.screen import Transcript


class _App:
    def __init__(self, mem):
        self.theme = theme.get("fool")
        self.pages_mem = mem
        self.settings = {}

    @property
    def t(self):
        return self.theme


class _Cmd(unittest.TestCase):
    def setUp(self):
        commands.load()
        self.dir = Path(tempfile.mkdtemp(prefix="yvsai-memcmd-"))
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)
        self.mem = Memory(
            global_dir=self.dir / "g",
            project_dir=self.dir / "p",
            index_path=self.dir / "index.db",
            scope="proj",
        )
        self.addCleanup(self.mem.close)
        self.tr = Transcript()
        R.set_sink(self.tr)
        R.set_transcript(self.tr)
        self.addCleanup(R.set_sink, None)
        self.addCleanup(R.set_transcript, None)
        self.app = _App(self.mem)

    def do(self, arg=""):
        commands.get("memory").handler(self.app, arg)

    def shown(self):
        return "".join(txt for _s, txt in self.tr.formatted())


class Listing(_Cmd):
    def test_empty_says_so(self):
        self.do("")
        self.assertIn("nothing", self.shown().lower())

    def test_list_shows_saved_pages(self):
        self.mem.write("fact", "durable", "the base_url is the root")
        self.do("")
        self.assertIn("base-url", self.shown())


class ViewOne(_Cmd):
    def test_view_prints_the_body(self):
        self.mem.write("fact", "durable", "the base_url is the root\n\nwhy")
        self.do("view the-base-url-is-the-root-why")
        self.assertIn("why", self.shown())


class PinAndForget(_Cmd):
    def test_pin_marks_the_page(self):
        self.mem.write("fact", "durable", "alpha body", name="a")
        self.do("pin a")
        self.assertTrue(self.mem.index.get("a").pinned)

    def test_forget_hides_it(self):
        self.mem.write("fact", "durable", "findable body", name="a")
        self.do("forget a")
        self.assertEqual(self.mem.search("findable"), [])


class Sweep(_Cmd):
    def test_sweep_runs_without_error(self):
        self.mem.write("fact", "durable", "keep me", name="a")
        self.do("sweep")
        self.assertIn("swe", self.shown().lower())


class ThereIsOnePass(_Cmd):
    """`/memory consolidate` and `core/consolidation.py` are gone."""

    def test_consolidate_is_not_a_verb(self):
        self.do("consolidate")
        self.assertIn("unknown", self.shown().lower())

    def test_the_module_and_the_setting_are_gone(self):
        import importlib.util

        from yvsai.core.params import ALL

        self.assertIsNone(importlib.util.find_spec("yvsai.core.consolidation"))
        self.assertNotIn("consolidation_model", ALL)

    def test_the_vector_stub_is_gone_too(self):
        """A seam nothing filled: `memory_vector.py` reported whether an
        undeclared optional dependency was importable and did nothing with the
        answer."""
        import importlib.util

        self.assertIsNone(
            importlib.util.find_spec("yvsai.store.memory_vector")
        )


if __name__ == "__main__":
    unittest.main()


class StoredTextIsNotMarkup(_Cmd):
    """A page body and a headline went into rich markup unescaped, so a `[/]`
    in either raised MarkupError and the command printed nothing and a
    `[link=…]` rendered."""

    def test_a_bracket_in_the_headline_lists(self):
        self.mem.write("fact", "durable", "grep for [/] in the tree", name="g")
        self.do("")
        self.assertIn("[/]", self.shown())

    def test_a_bracket_in_the_body_views(self):
        self.mem.write(
            "fact", "durable", "brackets\n\n[bold red]not a style[/]", name="b"
        )
        self.do("view b")
        self.assertIn("[bold red]not a style[/]", self.shown())
