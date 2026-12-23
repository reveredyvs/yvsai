from __future__ import annotations

from tests.pluginrig import Rig

FULL = """---
description: does it all
disallowedTools: Bash(git push *), Write, mcp__gh__merge
maxTurns: 7
skills:
  - a
  - x
background: true
isolation: worktree
memory: project
color: purple
autoCompactWindow: 120000
model: opus
permissionMode: bypassPermissions
initialPrompt: go
---
You do it all.
"""


class TheFields(Rig):
    def setUp(self):
        super().setUp()
        from yvsai.store import agent_types

        self.T = agent_types
        agent_types.reload()
        self.addCleanup(agent_types.reload)

    def kind(self, text: str, name: str = "f"):
        self.install(extra={f"agents/{name}.md": text})
        self.T.reload()
        return self.T.get(f"p:{name}")

    def test_every_field_is_read_into_the_type(self):
        t = self.kind(FULL)
        self.assertIsNotNone(t, self.T.problems())
        self.assertEqual(t.max_turns, 7)
        self.assertEqual(t.skills, ("a", "x"))
        self.assertTrue(t.background)
        self.assertEqual(t.isolation, "worktree")
        self.assertEqual(t.memory, "project")
        self.assertEqual(t.color, "purple")
        self.assertEqual(t.compact_window, 120_000)
        self.assertEqual(t.model, "opus")

    def test_disallowed_tools_are_denied_whole_whatever_the_specifier(self):
        t = self.kind(FULL)
        self.assertIn("bash", t.deny)
        self.assertIn("write_file", t.deny)
        self.assertIn("gh__merge", t.deny)

    def test_an_agent_naming_none_of_them_is_as_it_was(self):
        self.install()
        t = self.T.get("p:r")
        self.assertEqual(
            (t.max_turns, t.skills, t.background, t.isolation, t.memory),
            (0, (), False, "", ""),
        )
        self.assertEqual((t.color, t.compact_window, t.deny), ("", 0, ()))

    def test_a_bad_max_turns_is_refused_and_said(self):
        self.assertIsNone(self.kind(FULL.replace("7", "seven")))
        self.assertTrue(any("maxTurns" in p for p in self.T.problems()))

    def test_an_isolation_other_than_worktree_is_refused(self):
        self.assertIsNone(self.kind(FULL.replace("worktree", "vm")))
        self.assertTrue(any("isolation" in p for p in self.T.problems()))

    def test_a_memory_scope_outside_the_three_is_refused(self):
        self.assertIsNone(self.kind(FULL.replace("project", "everyone")))

    def test_a_compact_window_under_claudes_floor_is_refused(self):
        self.assertIsNone(self.kind(FULL.replace("120000", "5000")))

    def test_a_colour_not_on_claudes_list_is_display_only_and_dropped(self):
        t = self.kind(FULL.replace("purple", "#ff00ff"))
        self.assertIsNotNone(t)
        self.assertEqual(t.color, "")

    def test_inherit_is_the_sessions_model(self):
        self.assertEqual(self.kind(FULL.replace("opus", "inherit")).model, "")


class TheDenyAtTheRegistry(Rig):
    def setUp(self):
        super().setUp()
        from yvsai.store import agent_types
        from yvsai.tools.registry import registry

        agent_types.reload()
        self.addCleanup(agent_types.reload)
        saved = dict(registry.tools)
        self.addCleanup(
            lambda: (registry.tools.clear(), registry.tools.update(saved))
        )
        self.addCleanup(setattr, registry, "denied", set(registry.denied))
        self.addCleanup(setattr, registry, "allowed", registry.allowed)
        registry.tools.clear()
        self.registry = registry

    def applied(self, text: str):
        from yvsai.core import agents, child
        from yvsai.tools.builtin import BUILTIN_TOOLS

        self.install(extra={"agents/d.md": text})

        class Repl:
            settings = {}

        spec = agents.Spec(id="c8", goal="g", depth=1, agent_type="p:d")
        child._apply_type(Repl(), spec)
        for tool in BUILTIN_TOOLS:
            self.registry.add_tool(tool)
        return self.registry

    def test_a_disallowed_tool_is_never_offered_with_no_tools_list(self):
        reg = self.applied(
            "---\ndescription: d\ndisallowedTools: Bash\n---\nYou do.\n"
        )
        self.assertNotIn("bash", reg.tools)
        self.assertIn("write_file", reg.tools)
        self.assertIn("withheld", reg.dispatch("bash", {"command": "ls"}))

    def test_named_in_both_lists_it_is_removed(self):
        reg = self.applied(
            "---\ndescription: d\ntools: Read, Bash\n"
            "disallowedTools: Bash\n---\nYou do.\n"
        )
        self.assertNotIn("bash", reg.tools)
        self.assertIn("read_file", reg.tools)

    def test_a_disallowed_shell_still_makes_the_agent_a_writer_only_by_tools(
        self,
    ):
        """Taking the shell away narrows; it never decides access, which
        `tools` and `access` do."""
        from yvsai.store import agent_types

        self.install(
            extra={
                "agents/e.md": (
                    "---\ndescription: d\ntools: Read, Bash\n"
                    "disallowedTools: Bash\n---\nYou do.\n"
                )
            }
        )
        agent_types.reload()
        self.assertEqual(agent_types.get("p:e").access, "write")


class TheDigest(Rig):
    """What may widen an agent is part of what runs: an update that drops a
    `disallowedTools` entry or its `isolation` asks again."""

    def test_disallowed_and_isolation_are_on_the_agents_line(self):
        from yvsai.store.plugins import manifest, runs

        inst = self.install(extra={"agents/f.md": FULL})
        plan = manifest.read_plugin(inst.path, name_hint="p")
        _, lines = runs.runs_of(plan)
        (line,) = [x for x in lines if x.startswith("agent p:f ")]
        self.assertIn("disallowedTools=", line)
        self.assertIn("Write", line)
        self.assertIn("isolation=worktree", line)

    def test_an_agent_naming_neither_keeps_its_line(self):
        from yvsai.store.plugins import manifest, runs

        inst = self.install()
        plan = manifest.read_plugin(inst.path, name_hint="p")
        _, lines = runs.runs_of(plan)
        (line,) = [x for x in lines if x.startswith("agent p:r ")]
        self.assertEqual(line, "agent p:r tools=Grep,Read model=sonnet")
