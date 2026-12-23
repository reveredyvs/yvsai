"""A plugin, an MCP server or a skill added, changed or removed is in force at
the next typed message, with one rail row saying what came and went.
"""

from __future__ import annotations

import inspect
import io
import json
import re
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest import mock

from tests.pluginrig import Rig

_ANSI = re.compile(r"\x1b\[[0-9;]*m")


class _Live(Rig):
    start_errors: dict = {}
    # True starts servers for real, the fixture server among them.
    real_start = False

    def setUp(self):
        super().setUp()
        from yvsai.commands import mcp as cmd_mcp
        from yvsai.core import livereload
        from yvsai.mcp import manager as mgr
        from yvsai.store import skills
        from yvsai.tools import registry as reg_mod
        from yvsai.tools.agent import AgentSpawn
        from yvsai.tools.registry import Registry
        from yvsai.ui import render, theme

        self.lr = livereload
        livereload.reset()
        self.addCleanup(livereload.reset)
        self.mgr = mgr.Manager()
        self.started: list = []
        test = self

        real = self.mgr.start

        def start(name):
            test.started.append(name)
            if test.real_start:
                return real(name)
            return test.start_errors.get(name, "")

        self.addCleanup(self.mgr.shutdown)

        self.reg = Registry()
        self.reg.tools_enabled = True
        self.reg.add_tool(AgentSpawn())
        self.ix = skills.index
        for target, attr, value in (
            (self.ix, "root", self.home / "skills"),
            (self.ix, "_snapshot", ""),
            (self.ix, "_stamp", ()),
            (self.ix, "skills", {}),
            (mgr, "manager", self.mgr),
            (cmd_mcp, "manager", self.mgr),
            (reg_mod, "registry", self.reg),
            (self.mgr, "start", start),
        ):
            patch = mock.patch.object(target, attr, value)
            patch.start()
            self.addCleanup(patch.stop)
        from yvsai.store import agent_types

        agent_types.reload()
        self.addCleanup(agent_types.reload)
        self.refreshed = 0

        class App:
            t = theme.get("fool")

            def refresh_mcp_tools(self):
                test.refreshed += 1
                test.mgr.attach(test.reg)
                livereload.note_names()

        self.app = App()
        self.buf = io.StringIO()
        self.addCleanup(render.set_sink, render._sink)
        render.set_sink(self.buf)

    def servers(self, **servers):
        self.paths.mcp_file().write_text(
            json.dumps({"mcpServers": {n: s for n, s in servers.items()}})
        )

    def boot(self):
        """What a terminal's start leaves: the servers on disk read, the skills
        list taken, then the baseline."""
        self.mgr.reload()
        self.ix.refresh_snapshot()
        self.lr.prime(self.app)

    def screen(self) -> str:
        return " ".join(_ANSI.sub("", self.buf.getvalue()).split())


SERVER = {"command": "true", "args": []}
FAKE = str(Path(__file__).parent / "fixtures" / "fake_mcp_server.py")


class NothingMovedNothingReloads(_Live):
    def test_a_message_with_nothing_changed(self):
        self.boot()
        self.assertFalse(self.lr.check(self.app))
        self.assertEqual((self.started, self.refreshed), ([], 0))
        self.assertEqual(self.screen(), "")


class AServerChangedByHand(_Live):
    def test_one_written_into_mcp_json_starts_at_the_next_message(self):
        self.boot()
        self.servers(notes=SERVER)
        self.assertTrue(self.lr.check(self.app))
        self.assertEqual(self.started, ["notes"])
        self.assertEqual(self.refreshed, 1)
        self.assertIn("Reload", self.screen())
        self.assertIn("+1 server notes", self.screen())

    def test_one_taken_out_stops(self):
        self.servers(notes=SERVER)
        self.boot()
        self.servers()
        self.assertTrue(self.lr.check(self.app))
        self.assertNotIn("notes", self.mgr.servers)
        self.assertIn("−1 server notes", self.screen())

    def test_one_that_does_not_start_is_said(self):
        self.start_errors = {"notes": "no such program"}
        self.boot()
        self.servers(notes=SERVER)
        self.lr.check(self.app)
        self.assertIn("notes did not start", self.screen())

    def test_a_doors_own_install_is_not_said_twice(self):
        self.boot()
        self.servers(notes=SERVER)
        self.mgr.reload()
        self.app.refresh_mcp_tools()
        self.lr.check(self.app)
        self.assertNotIn("Reload", self.screen())


class ARealServer(_Live):
    real_start = True

    def test_its_tools_are_in_the_next_request(self):
        """The headline, end to end: a server written into mcp.json by hand is
        started for real and its tools reach the array the next request sends.
        """
        self.boot()
        self.servers(notes={"command": sys.executable, "args": [FAKE]})
        self.assertTrue(self.lr.check(self.app))
        sent = [s["function"]["name"] for s in self.reg.tool_schemas()]
        self.assertTrue(
            any(n.startswith("notes") and n.endswith("echo") for n in sent),
            sent,
        )
        self.assertIn("starting notes", self.screen())

    def test_the_doors_own_add_is_not_restarted_or_said_again(self):
        """`/mcp add` keeps the server as it built it and writes the file; the
        check after it must not read the file back as a change and start the
        server a second time (the advisor's review)."""
        from yvsai.backend import providers as prov
        from yvsai.commands.mcp import cmd_mcp

        keys: dict = {}
        self.addCleanup(setattr, prov, "secrets", prov.secrets)
        prov.secrets = NS(
            set=lambda k, v: keys.__setitem__(k, v) or "the test keyring",
            get=keys.get,
        )
        self.boot()
        app = NS(
            t=self.app.t,
            screen=NS(ask_approval=lambda *a, **k: "once"),
            ask_secret=lambda *a, **k: "",
            refresh_mcp_tools=self.app.refresh_mcp_tools,
            _on_prompt_change=lambda: None,
        )
        cmd_mcp(
            app,
            f"add notes -e MODE_X=1 -e API_KEY=sk-1 -- {sys.executable} {FAKE}",
        )
        self.assertIn("notes", self.mgr.servers)
        self.assertTrue(self.mgr.servers["notes"].connected)
        self.buf.truncate(0)
        self.buf.seek(0)
        self.lr.check(self.app)
        self.assertEqual(self.started, ["notes"])
        self.assertNotIn("Reload", self.screen())


class ASkillDroppedIn(_Live):
    def test_it_reaches_the_prompts_skills_list(self):
        self.boot()
        self.assertNotIn("greet", self.ix._snapshot)
        d = self.home / "skills" / "greet"
        d.mkdir(parents=True)
        (d / "SKILL.md").write_text(
            "---\nname: greet\ndescription: Say hello to the person.\n"
            "---\n\nSay hello.\n"
        )
        self.assertTrue(self.lr.check(self.app))
        self.assertIn("greet", self.ix._snapshot)
        self.assertIn("+1 skill greet", self.screen())


class APluginInstalledElsewhere(_Live):
    def test_its_skills_reach_the_prompt_and_it_is_named(self):
        self.boot()
        inst = self.install(drop=(".mcp.json",))
        self.assertTrue(self.lr.check(self.app))
        self.assertIn("p:a", self.ix._snapshot)
        self.assertIn(inst.name, self.screen())
        self.assertIn("plugin", self.screen())
        # Its agent type reaches the spawn tool's list.
        self.assertIn("p:r", self.reg.tools["subagent_spawn"].description)

    def test_it_taken_off_is_gone_from_the_list(self):
        inst = self.install(drop=(".mcp.json",))
        self.boot()
        self.assertIn("p:a", self.ix._snapshot)
        self.update(inst, enabled=False)
        self.assertTrue(self.lr.check(self.app))
        self.assertNotIn("p:a", self.ix._snapshot)
        self.assertIn("−1 plugin", self.screen())


class AnAgentType(_Live):
    def test_one_written_by_hand_reaches_the_spawn_tool(self):
        self.boot()
        d = self.paths.agent_types_dir()
        d.mkdir(parents=True, exist_ok=True)
        (d / "scout.md").write_text(
            "---\nname: scout\ndescription: Looks ahead and reports what it "
            "saw.\naccess: read\n---\n\nYou are a scout.\n"
        )
        self.assertTrue(self.lr.check(self.app))
        self.assertIn("scout", self.reg.tools["subagent_spawn"].description)
        self.assertIn("+1 agent type scout", self.screen())


class TheCommand(_Live):
    def test_reload_with_nothing_new_says_so(self):
        from yvsai import commands

        commands.load()
        self.boot()
        cmd = commands.get("reload")
        self.assertIsNotNone(cmd)
        cmd.handler(self.app, "")
        self.assertIn("nothing new", self.screen())


class TheWiring(unittest.TestCase):
    def test_a_typed_message_asks_first(self):
        from yvsai import app as app_mod

        self.assertIn(
            "livereload.check(self)", inspect.getsource(app_mod.Repl.send)
        )
        self.assertIn(
            "livereload.prime(self)", inspect.getsource(app_mod.Repl.run)
        )


if __name__ == "__main__":
    unittest.main()
