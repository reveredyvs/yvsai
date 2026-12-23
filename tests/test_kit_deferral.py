"""The built-in kit rides behind tool_search past a count, like MCP does."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.tools import registry as R  # noqa: E402
from yvsai.tools.registry import Registry, Tool  # noqa: E402

EXTRAS = {
    "scratch_write": "Append a note to your scratch pad.",
    "scratch_read": "Read your scratch pad.",
    "cron_list": "List the scheduled tasks.",
    "cron_create": "Schedule a task.",
    "install_timer": "Install a systemd or launchd unit.",
    "present_file": "Show the person a file.",
    "project_doc": "Write the repo's AGENTS.md.",
    "session_search": "Search past sessions.",
    "skill_draft": "Propose a new skill.",
    "remote_message_user": "Send the person a message on the phone.",
}


def _fake(name: str, desc: str) -> Tool:
    return type(
        "T" + name.title().replace("_", ""),
        (Tool,),
        {
            "name": name,
            "description": desc,
            "parameters": {"type": "object", "properties": {}},
            "run": lambda self, **kw: "ok",
        },
    )()


def _populate(reg: Registry) -> None:
    for n in sorted(R.KIT_CORE):
        reg.add_tool(_fake(n, f"core tool {n}"))
    for n, d in EXTRAS.items():
        reg.add_tool(_fake(n, d))


class Parking(unittest.TestCase):
    def test_extras_are_parked_past_the_count(self):
        reg = Registry()
        _populate(reg)
        parked = reg.park_extras()
        self.assertEqual(set(parked), set(EXTRAS))
        self.assertTrue(R.KIT_CORE <= set(reg.tools))
        self.assertLessEqual(len(reg.tool_schemas() or []), len(R.KIT_CORE))

    def test_a_small_kit_is_left_alone(self):
        reg = Registry()
        for n in list(R.KIT_CORE)[:5]:
            reg.add_tool(_fake(n, "x"))
        reg.add_tool(_fake("scratch_write", "notes"))
        self.assertEqual(reg.park_extras(), [])
        self.assertIn("scratch_write", reg.tools)

    def test_calling_a_parked_tool_names_the_remedy(self):
        reg = Registry()
        _populate(reg)
        reg.park_extras()
        out = reg.dispatch("scratch_write", {"text": "x"})
        self.assertIn("tool_search", out)
        self.assertIn("scratch_write", out)

    def test_the_registry_says_where_a_name_is(self):
        """A gateway that aliases tool names refuses a name it never allocated,
        so a call to a parked tool can fail upstream and never reach dispatch.
        """
        reg = Registry()
        _populate(reg)
        reg.park_extras()
        self.assertEqual(reg.locate("bash"), "loaded")
        self.assertEqual(reg.locate("scratch_write"), "parked")
        self.assertEqual(reg.locate("no_such_tool"), "unknown")
        self.assertEqual(
            reg.remedy_for_unreached("scratch_write"),
            reg.dispatch("scratch_write", {}),
        )
        self.assertIn("no tool named", reg.remedy_for_unreached("no_such"))
        self.assertIsNone(reg.remedy_for_unreached("bash"))

    def test_the_core_set_is_what_the_trace_uses(self):
        for n in (
            "bash",
            "read_file",
            "edit_file",
            "write_file",
            "grep",
            "glob",
            "todo",
            "web_search",
            "fetch",
            "ask_user",
            "memory_write",
            "memory_read",
            "skill_load",
            "goal",
            "job_status",
            "view_media",
            "compute",
        ):
            self.assertIn(n, R.KIT_CORE)

    def test_the_owner_added_delegation_and_the_two_hurried_ones(self):
        for n in (
            "subagent_spawn",
            "subagent_message",
            "subagent_status",
            "subagent_inbox",
            "agents_here",
            "peer_message",
            "job_kill",
            "sudo_request",
        ):
            with self.subTest(tool=n):
                self.assertIn(n, R.KIT_CORE)

    def test_the_threshold_is_thirty_and_holds_the_core(self):
        """The kit parks past the core's own size, never inside it."""
        self.assertEqual(R.KIT_DEFER_COUNT, 30)
        self.assertLessEqual(len(R.KIT_CORE), R.KIT_DEFER_COUNT)


class LoadingOnDemand(unittest.TestCase):
    def setUp(self):
        from yvsai.mcp.manager import Manager

        self.reg = R.registry
        self.saved = (
            dict(self.reg.tools),
            dict(getattr(self.reg, "parked", {})),
        )
        self.reg.tools.clear()
        self.reg.parked.clear()
        _populate(self.reg)
        self.m = Manager()
        self.m.attach(self.reg)

    def tearDown(self):
        self.reg.tools.clear()
        self.reg.tools.update(self.saved[0])
        self.reg.parked.clear()
        self.reg.parked.update(self.saved[1])

    def test_attach_parks_and_offers_tool_search(self):
        self.assertIn("tool_search", self.reg.tools)
        self.assertNotIn("scratch_write", self.reg.tools)
        self.assertIn("scratch_write", self.reg.parked)

    def test_the_index_block_lists_the_parked_names(self):
        block = self.m.index_block()
        self.assertIn("scratch_write", block)
        self.assertIn("not yet loaded", block.lower())

    def test_tool_search_by_name_loads_a_parked_tool(self):
        out = self.m.search_tools("", ["scratch_write"])
        self.assertIn("scratch_write", self.reg.tools)
        self.assertIn("Loaded 1", out)
        self.assertNotIn("scratch_write", self.m.index_block())

    def test_tool_search_by_capability_loads_a_parked_tool(self):
        self.m.search_tools("scratch pad", [])
        self.assertIn("scratch_write", self.reg.tools)


class ALoadedToolStaysLoaded(LoadingOnDemand):
    """Read off the first post-parking session's trace:
    `tool_search(names=['skill_list'])` answered "Loaded 1", the next
    `turn_start` still said `tools: 30`."""

    def setUp(self):
        super().setUp()
        # `tool_schemas()` answers None with tools off, which reads as
        # an empty list here and would fail the wrong way.
        had = self.reg.tools_enabled
        self.reg.tools_enabled = True
        self.addCleanup(setattr, self.reg, "tools_enabled", had)

    @staticmethod
    def _names(schemas) -> list[str]:
        return [s.get("function", s).get("name") for s in schemas or []]

    def test_the_next_request_can_still_call_it(self):
        before = self._names(self.reg.tool_schemas())
        out = self.m.search_tools("", ["scratch_write"])
        self.assertIn("tool_call", out)
        self.assertEqual(self._names(self.reg.tool_schemas()), before)
        self.assertIn("scratch_write", self.reg.tools)
        self.assertIn("scratch_write", self.reg.late)
        # And re-parking, which runs on every request, lets it be.
        self.reg.tool_schemas()
        self.assertIn("scratch_write", self.reg.tools)

    def test_a_cold_point_puts_it_in_the_array(self):
        self.m.search_tools("", ["scratch_write"])
        self.assertEqual(self.reg.settle(), ["scratch_write"])
        self.assertIn("scratch_write", self._names(self.reg.tool_schemas()))

    def test_a_second_search_for_it_says_already_loaded(self):
        # The MCP path answers a repeat with "Already loaded, call
        # directly"
        self.m.search_tools("", ["scratch_write"])
        out = self.m.search_tools("", ["scratch_write"])
        self.assertIn("Already loaded", out)
        self.assertNotIn("error", out)

    def test_a_reload_parks_it_again(self):
        # The control, and the cold point park_extras's docstring
        # names: /mcp reload re-attaches, which is a new prefix anyway.
        self.m.search_tools("", ["scratch_write"])
        self.m.attach(self.reg)
        self.assertIn("scratch_write", self.reg.parked)
        self.assertNotIn("scratch_write", self.reg.tools)


if __name__ == "__main__":
    unittest.main()
