"""A save writes the server it changed, never the whole set in memory."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.mcp import config as mcp_config  # noqa: E402
from yvsai.mcp.manager import Manager, Server  # noqa: E402


def _restore(prev):
    if prev is None:
        os.environ.pop("YVSAI_HOME", None)
    else:
        os.environ["YVSAI_HOME"] = prev


class _Home(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.addCleanup(_restore, os.environ.get("YVSAI_HOME"))
        os.environ["YVSAI_HOME"] = tmp.name
        self.write(
            {
                "a": {"command": "echo", "args": ["a"]},
                "b": {"command": "echo", "args": ["b"]},
            }
        )
        self.mgr = Manager()
        self.mgr.reload()

    def write(self, servers: dict) -> None:
        path = mcp_config.config_file()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"mcpServers": servers}))

    def on_disk(self) -> dict:
        return json.loads(mcp_config.config_file().read_text())["mcpServers"]


class AnotherTerminalsServerSurvives(_Home):
    def test_a_toggle_keeps_a_server_added_since(self):
        disk = self.on_disk()
        disk["c"] = {"command": "echo", "args": ["c"]}
        self.write(disk)
        self.mgr.servers["a"].spec.disabled = True
        self.mgr.save("a")
        after = self.on_disk()
        self.assertTrue(after["a"]["disabled"])
        self.assertIn("c", after)

    def test_a_removal_removes_that_one(self):
        self.mgr.servers.pop("a")
        self.mgr.save("a")
        self.assertEqual(set(self.on_disk()), {"b"})

    def test_a_new_one_is_added_beside_the_rest(self):
        self.mgr.servers["n"] = Server(
            mcp_config.ServerSpec(name="n", command="echo")
        )
        self.mgr.save("n")
        self.assertEqual(set(self.on_disk()), {"a", "b", "n"})


class AChildsInMemoryOffIsNotPersisted(_Home):
    def test_only_the_named_server_is_written(self):
        self.mgr.servers["b"].spec.disabled = True
        self.mgr.servers["a"].spec.disabled_tools = frozenset({"x"})
        self.mgr.save("a")
        self.assertNotIn("disabled", self.on_disk()["b"])

    def test_a_per_tool_switch_names_its_server(self):
        from yvsai.mcp.manager import MCPTool

        self.mgr.servers["b"].spec.disabled = True
        srv = self.mgr.servers["a"]
        srv.tools = [MCPTool("a", {"name": "t"}, self.mgr)]
        self.assertTrue(self.mgr.disable_tool("a", "t"))
        disk = self.on_disk()
        self.assertEqual(disk["a"]["disabledTools"], ["t"])
        self.assertNotIn("disabled", disk["b"])


class ABrokenFileIsNotWrittenOver(_Home):
    def test_the_save_refuses_and_the_file_is_as_it_was(self):
        path = mcp_config.config_file()
        path.write_text('{"mcpServers": {"a": ')
        self.mgr.servers["a"].spec.disabled = True
        with self.assertRaises(ValueError):
            self.mgr.save("a")
        self.assertEqual(path.read_text(), '{"mcpServers": {"a": ')


class ASaveNamesWhatItChanged(_Home):
    def test_no_name_is_a_mistake_not_everything(self):
        with self.assertRaises(TypeError):
            self.mgr.save()


if __name__ == "__main__":
    unittest.main()
