from __future__ import annotations

import shutil
import tempfile
import unittest
from pathlib import Path


class ChildToolbelt(unittest.TestCase):
    def _register_into_a_clean_registry(self, access="write", agent_type=""):
        from yvsai.core import agents, child
        from yvsai.core.todo import Todo
        from yvsai.store.memory_pages import Memory
        from yvsai.tools.registry import registry

        _memdir = tempfile.mkdtemp(prefix="yvsai-childbelt-")
        self.addCleanup(shutil.rmtree, _memdir, ignore_errors=True)

        class _FakeRepl:
            def __init__(self):
                self.pages_mem = Memory(
                    global_dir=Path(_memdir) / "g",
                    project_dir=Path(_memdir) / "p",
                    index_path=Path(_memdir) / "index.db",
                    scope="tests",
                )
                self.todo = Todo()
                self.approval_prompt = None

            def _view_media(self, path, kind):
                return ""

            def _goal_scope(self):
                return ""

            def _advisor(self, mode="advise", focus=""):
                return ""

        saved = dict(registry.tools)
        saved_enabled = registry.tools_enabled
        # _register installs a process-local plan_gate closing over
        # this FakeRepl's empty todo.
        self.addCleanup(
            lambda: (
                registry.tools.clear(),
                registry.tools.update(saved),
                setattr(registry, "tools_enabled", saved_enabled),
                setattr(registry, "plan_gate", None),
            )
        )
        registry.tools.clear()
        from yvsai.tools import permissions

        self.addCleanup(
            setattr,
            permissions.approvals,
            "read_role",
            permissions.approvals.read_role,
        )
        spec = agents.Spec(
            id="tb",
            goal="g",
            parent="p",
            depth=1,
            access=access,
            agent_type=agent_type,
        )
        self.addCleanup(setattr, registry, "denied", set(registry.denied))
        from yvsai.tools.goal import GoalTool

        for attr in ("scope_hook", "session_hook"):
            self.addCleanup(setattr, GoalTool, attr, vars(GoalTool)[attr])
        self._repl = _FakeRepl()
        child._register(self._repl, spec)
        return set(registry.tools)

    def test_the_goal_check_is_handed_the_childs_session(self):
        """A child's goal check meets the child's own plugin hooks
        (`goalcheck._hooks_first`), as a terminal's meets its own."""
        from yvsai.tools.goal import GoalTool

        self._register_into_a_clean_registry()
        self.assertIs(GoalTool()._session(), self._repl)

    def test_a_type_withholds_its_tools_from_the_toolbelt(self):
        """A type's `deny` reaches the real registration, not only the helper:
        the tools it names are absent after `_register`."""
        from yvsai import paths
        from yvsai.store import agent_types

        d = paths.agent_types_dir()
        d.mkdir(parents=True, exist_ok=True)
        f = d / "quiet.md"
        f.write_text(
            "---\nname: quiet\ndescription: d\naccess: write\n"
            "deny: [present_file, fetch]\n---\n\nYou are quiet.\n"
        )
        self.addCleanup(agent_types.reload)
        self.addCleanup(f.unlink)
        agent_types.reload()
        names = self._register_into_a_clean_registry(agent_type="quiet")
        self.assertNotIn("present_file", names)
        self.assertNotIn("fetch", names)
        self.assertIn("read_file", names)

    def test_a_read_child_sets_the_read_role_at_the_door(self):
        from yvsai.tools import permissions

        self._register_into_a_clean_registry(access="read")
        self.assertTrue(permissions.approvals.read_role)

    def test_a_write_child_does_not(self):
        from yvsai.tools import permissions

        self._register_into_a_clean_registry(access="write")
        self.assertFalse(permissions.approvals.read_role)

    def test_the_advisor_is_absent_when_off(self):
        from yvsai import paths
        from yvsai.store import config_io

        f = paths.settings_file()
        had = f.exists()
        prev = f.read_text() if had else ""
        config_io.save(f, {"advisor_enabled": False})
        self.addCleanup(
            lambda: f.write_text(prev) if had else f.unlink(missing_ok=True)
        )
        names = self._register_into_a_clean_registry()
        self.assertNotIn("advisor", names)

    def test_the_advisor_is_present_when_on(self):
        from yvsai import paths
        from yvsai.store import config_io

        f = paths.settings_file()
        had = f.exists()
        prev = f.read_text() if had else ""
        config_io.save(f, {"advisor_enabled": True})
        self.addCleanup(
            lambda: f.write_text(prev) if had else f.unlink(missing_ok=True)
        )
        names = self._register_into_a_clean_registry()
        self.assertIn("advisor", names)

    def test_the_parent_tools_a_child_gains_are_present(self):
        names = self._register_into_a_clean_registry()
        for want in (
            "bash",
            "view_media",
            "goal",
            "todo",
            "scratch_write",
            "scratch_read",
            "scratch_clear",
            "suggest_memory",  # propose-only
            "memory_search",  # read
            "memory_read",  # read
        ):
            self.assertIn(want, names, f"child is missing {want}")

    def test_ask_user_is_absent_a_child_runs_autonomously(self):
        names = self._register_into_a_clean_registry()
        self.assertNotIn("ask_user", names)

    def test_the_memory_write_tool_is_absent_propose_only(self):
        # A child reads memory but does not write it
        names = self._register_into_a_clean_registry()
        self.assertNotIn("memory_write", names)
        self.assertNotIn("memory_forget", names)
        self.assertNotIn("memory_pin", names)

    def test_the_doctor_is_there_for_the_skill_that_names_it(self):
        # A child carries the skills index, and the `yvsai` skill says
        # to run the doctor tool first
        from yvsai.store import skills

        text = (skills._seed_source() / "yvsai" / "SKILL.md").read_text()
        self.assertIn("`doctor` tool", text)
        for access in ("write", "read"):
            with self.subTest(access=access):
                names = self._register_into_a_clean_registry(access=access)
                self.assertIn("doctor", names)

    def test_the_agent_tools_are_still_there(self):
        names = self._register_into_a_clean_registry()
        self.assertIn("subagent_spawn", names)  # depth 1 can still spawn
        self.assertIn("subagent_message", names)


if __name__ == "__main__":
    unittest.main()
