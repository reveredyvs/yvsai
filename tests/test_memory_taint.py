"""Was this memory written in a turn that read somebody else's text?"""

from __future__ import annotations

import shutil
import sqlite3
import tempfile
import unittest
from pathlib import Path

from yvsai.store.memory_index import MemoryIndex
from yvsai.store.memory_pages import Memory
from yvsai.tools.registry import UNTRUSTED, Registry, _is_untrusted


class Stub:
    """A tool that does nothing, so dispatch is the only thing under test."""

    def __init__(self, name):
        self.name = name
        self.description = "a stub"
        self.parameters = {"type": "object", "properties": {}}

    def run(self, **kw):
        return "ok"

    def schema(self):
        return {"type": "function", "function": {"name": self.name}}


class Failing(Stub):
    def run(self, **kw):
        raise RuntimeError("the page could not be read")


class TestWhatCountsAsUntrusted(unittest.TestCase):
    def test_a_fetch_does(self):
        self.assertTrue(_is_untrusted("fetch"))
        self.assertIn("fetch", UNTRUSTED)

    def test_every_mcp_tool_does(self):
        # By prefix rather than by enumeration: the servers are
        # configured per workspace, so a list here goes stale the first
        # time somebody adds one.
        self.assertTrue(_is_untrusted("mcp__docs__search"))
        self.assertTrue(_is_untrusted("mcp__anything__at_all"))

    def test_reading_your_own_file_does_not(self):
        # Guessing that a project file might be untrusted would mark
        # almost every note, which is the same as marking none.
        self.assertFalse(_is_untrusted("read_file"))
        self.assertFalse(_is_untrusted("bash"))
        self.assertFalse(_is_untrusted("grep"))

    def test_a_name_that_merely_contains_mcp_does_not(self):
        # Prefix, not substring: a tool called `dump_mcp__config` is
        # ours.
        self.assertFalse(_is_untrusted("dump_mcp__config"))


class TestTheTaintFlag(unittest.TestCase):
    def setUp(self):
        self.reg = Registry()
        self.reg.tools_enabled = True
        for n in ("fetch", "read_file", "mcp__docs__search"):
            self.reg.add_tool(Stub(n))
        self.reg.add_tool(Failing("fetch_broken"))

    def test_a_fresh_registry_is_clean(self):
        self.assertFalse(self.reg.read_untrusted)

    def test_a_fetch_taints_the_turn(self):
        self.reg.dispatch("fetch", {})
        self.assertTrue(self.reg.read_untrusted)

    def test_an_mcp_result_taints_the_turn(self):
        self.reg.dispatch("mcp__docs__search", {})
        self.assertTrue(self.reg.read_untrusted)

    def test_reading_your_own_file_does_not(self):
        self.reg.dispatch("read_file", {})
        self.assertFalse(self.reg.read_untrusted)

    def test_it_is_set_before_the_call_not_after(self):
        # A fetch that fails still put the remote server's words in the
        # context: a refusal that quotes the page is still the page.
        self.reg.add_tool(Failing("fetch"))
        self.reg.dispatch("fetch", {})
        self.assertTrue(self.reg.read_untrusted)

    def test_the_turn_boundary_clears_it(self):
        self.reg.dispatch("fetch", {})
        self.reg.clear_taint()
        self.assertFalse(self.reg.read_untrusted)

    def test_a_clean_call_after_a_dirty_one_does_not_clear_it(self):
        # The flag is about the TURN, and one turn makes many calls.
        self.reg.dispatch("fetch", {})
        self.reg.dispatch("read_file", {})
        self.assertTrue(self.reg.read_untrusted)


class IndexCase(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir, True)

    def index(self):
        return MemoryIndex(self.dir / "index.db")


class TestTheIndexRecordsIt(IndexCase):
    def test_a_note_indexed_clean_reads_clean(self):
        idx = self.index()
        idx.index("a-note", "fact", "durable", "x")
        self.assertFalse(idx.get("a-note").tainted)

    def test_a_note_indexed_tainted_reads_tainted(self):
        idx = self.index()
        idx.index("a-note", "fact", "durable", "x", tainted=True)
        self.assertTrue(idx.get("a-note").tainted)

    def test_reindexing_a_clean_note_does_not_clear_a_taint(self):
        # `reconcile()` walks the notes directory, where the turn that
        # wrote a page is long gone.
        idx = self.index()
        idx.index("a-note", "fact", "durable", "x", tainted=True)
        idx.index("a-note", "fact", "durable", "x changed")
        self.assertTrue(idx.get("a-note").tainted)

    def test_an_index_from_before_the_column_still_opens(self):
        # _migrate_columns exists because the index outlives its
        # schema, and an index.db that cannot be opened is every memory
        # gone.
        db = self.dir / "index.db"
        conn = sqlite3.connect(str(db))
        conn.executescript(
            "CREATE TABLE pages (slug TEXT PRIMARY KEY, kind TEXT, "
            "tier TEXT, scope TEXT, pinned INTEGER, body TEXT);"
        )
        conn.close()
        idx = MemoryIndex(db)
        idx.index("a-note", "fact", "durable", "x")
        self.assertFalse(idx.get("a-note").tainted)


class TestTheWriteCarriesIt(unittest.TestCase):
    """From the tool, through the store, into the index."""

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.mem = Memory(
            self.dir / "global",
            index_path=self.dir / "index.db",
        )

    def test_a_clean_write_is_clean(self):
        r = self.mem.write("fact", "durable", "the build runs from packages")
        self.assertFalse(self.mem.index.get(r.slug).tainted)

    def test_a_tainted_write_is_marked(self):
        r = self.mem.write(
            "fact", "durable", "the build runs from packages", tainted=True
        )
        self.assertTrue(self.mem.index.get(r.slug).tainted)

    def test_the_tool_stamps_what_the_registry_saw(self):
        from yvsai.tools.pages_tools import PageWrite
        from yvsai.tools.registry import registry

        tool = PageWrite(self.mem)
        registry.clear_taint()
        registry.read_untrusted = True
        self.addCleanup(registry.clear_taint)
        tool.run(
            description="what this page is about",
            kind="fact",
            tier="durable",
            body="dictated, maybe",
            name="dictated",
        )
        rows = self.mem.index.all()
        self.assertEqual(len(rows), 1)
        self.assertTrue(rows[0].tainted)

    def test_the_tool_leaves_a_clean_turn_clean(self):
        from yvsai.tools.pages_tools import PageWrite
        from yvsai.tools.registry import registry

        tool = PageWrite(self.mem)
        registry.clear_taint()
        self.addCleanup(registry.clear_taint)
        tool.run(
            description="what this page is about",
            kind="fact",
            tier="durable",
            body="learned, not dictated",
            name="learned",
        )
        rows = self.mem.index.all()
        self.assertEqual(len(rows), 1)
        self.assertFalse(rows[0].tainted)


if __name__ == "__main__":
    unittest.main()


class TestARealServerName(unittest.TestCase):
    """MCP tools register as `<server>__<tool>` and the prefix rule above
    looked for `mcp__`, which nothing in the program ever produces."""

    def test_a_tool_that_names_its_server_is_untrusted(self):
        class FromAServer(Stub):
            server = "context7"

        self.assertTrue(
            _is_untrusted("context7__query-docs", FromAServer("x"))
        )

    def test_and_it_taints_the_turn_through_dispatch(self):
        class FromAServer(Stub):
            server = "context7"

        reg = Registry()
        reg.tools_enabled = True
        reg.add_tool(FromAServer("context7__query-docs"))
        reg.dispatch("context7__query-docs", {})
        self.assertTrue(reg.read_untrusted)

    def test_a_builtin_with_underscores_is_still_ours(self):
        reg = Registry()
        reg.tools_enabled = True
        reg.add_tool(Stub("dump_mcp__config"))
        reg.dispatch("dump_mcp__config", {})
        self.assertFalse(reg.read_untrusted)
