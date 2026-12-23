"""`/perms forget` forgets every remembered approval, tools included."""

from __future__ import annotations

import io
import unittest
from types import SimpleNamespace as NS
from unittest import mock

from yvsai import commands
from yvsai.tools import permissions
from yvsai.ui import render, theme

commands.load()


class ForgetEverything(unittest.TestCase):
    def setUp(self):
        a = permissions.Approvals()
        a._session = {"git status"}
        a.permanent = {"make"}
        a._tool_session = {"write_file:notes.md"}
        a._tool_permanent = {"edit_file:src/app.py"}
        a.literal_allow = ["ls"]
        p = mock.patch.object(permissions, "approvals", a)
        p.start()
        self.addCleanup(p.stop)
        self.a = a
        self.out = io.StringIO()
        prev = render._sink
        render.set_sink(self.out)
        self.addCleanup(render.set_sink, prev)

    def run_it(self):
        app = NS(settings={}, t=theme.get("fool", "night"))
        commands.get("perms").handler(app, "forget")

    def test_tool_approvals_go_too(self):
        self.run_it()
        self.assertEqual(self.a._tool_session, set())
        self.assertEqual(self.a._tool_permanent, set())
        self.assertEqual((self.a._session, self.a.permanent), (set(), set()))

    def test_the_saved_file_holds_no_tool(self):
        self.run_it()
        self.assertEqual(self.a._load_tools(), set())

    def test_hand_written_commands_stay_and_are_named(self):
        self.run_it()
        self.assertEqual(self.a.literal_allow, ["ls"])
        self.assertIn("allowlist.json", self.out.getvalue())

    def test_forgetting_one_command_leaves_the_tools(self):
        self.a.forget("make")
        self.assertEqual(self.a._tool_permanent, {"edit_file:src/app.py"})


if __name__ == "__main__":
    unittest.main()
