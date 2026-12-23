"""The pages memory, wired into the prompt assembly."""

from __future__ import annotations

import shutil
import tempfile
import time
import unittest
from pathlib import Path

from yvsai import app as app_mod
from yvsai.store.memory_pages import Memory
from yvsai.tools import registry
from yvsai.tools.pages_tools import read_tools, write_tools


def _stub(pages_mem):
    class Stub:
        system_prompt = "You are helpful."
        _started_at = time.time()
        _scope = "tests"
        _goal_scope = staticmethod(lambda: "session/tests")
        _env_block = app_mod.Repl._env_block
        _system_blocks = app_mod.Repl._system_blocks

    Stub.pages_mem = pages_mem
    return Stub()


class TheSwap(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="yvsai-wire-"))
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)
        self._was = getattr(registry, "tools_enabled", False)
        registry.tools_enabled = True
        self.addCleanup(setattr, registry, "tools_enabled", self._was)

    def test_no_memory_block_when_memory_is_off(self):
        # pages_mem is None (memory off / FTS5 absent): no memory block
        # at all. The flat store it replaced is retired, so there is
        # nothing to fall back to.
        blocks = _stub(None)._system_blocks()
        joined = "\n".join(blocks)
        self.assertNotIn("MEMORY (", joined)

    def test_pages_block_replaces_flat_block_when_on(self):
        mem = Memory(
            global_dir=self.dir / "g",
            project_dir=self.dir / "p",
            index_path=self.dir / "index.db",
            scope="tests",
        )
        self.addCleanup(mem.close)
        mem.write("fact", "durable", "the base_url is the root")
        mem.refresh_snapshot()
        joined = "\n".join(_stub(mem)._system_blocks())
        self.assertIn("base-url", joined)
        self.assertNotIn("FLAT-MEMORY-BLOCK", joined)


class VerticalThroughDispatch(unittest.TestCase):
    """The whole slice the way the model reaches it: registry.dispatch ->
    tool.run -> facade -> index."""

    def test_write_then_search_through_the_registry(self):
        d = Path(tempfile.mkdtemp(prefix="yvsai-disp-"))
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        mem = Memory(
            global_dir=d / "g",
            project_dir=d / "p",
            index_path=d / "index.db",
            scope="tests",
        )
        self.addCleanup(mem.close)
        reg = registry.Registry()
        reg.tools_enabled = True
        for tl in [*write_tools(mem), *read_tools(mem)]:
            reg.add_tool(tl)
        out = reg.dispatch(
            "memory_write",
            {
                "kind": "project",
                "tier": "durable",
                "description": "where the API root lives",
                "body": "the base_url is root",
                "name": "base-url",
            },
        )
        self.assertIn("base-url", out)
        res = reg.dispatch("memory_search", {"query": "base_url"})
        self.assertIn("base-url", res)


if __name__ == "__main__":
    unittest.main()
