"""The tools the model always has, registered in one place."""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))


def _restore_home(prev) -> None:
    if prev is None:
        os.environ.pop("YVSAI_HOME", None)
    else:
        os.environ["YVSAI_HOME"] = prev


# The always-on tools that do NOT depend on memory being available.
ALWAYS_ON = frozenset(
    {
        # the stateless core (BUILTIN_TOOLS)
        "bash",
        "read_file",
        "write_file",
        "edit_file",
        "grep",
        "glob",
        "list_dir",
        "fetch",
        "web_search",
        "compute",
        "present_file",
        "session_search",
        "skill_draft",
        "sudo_request",
        "job_status",
        "job_kill",
        "job_watch",
        # the state-bound groups this refactor gathered
        "todo",
        "goal",
        "advisor",
        "cron_create",
        "ask_user",
        "view_media",
        "scratch_write",
        "spec_write",
        "plan_write",
        "ask_for_approval",
    }
)

# These register elsewhere and must not leak into the built-in pass.
NOT_BUILTIN = frozenset(
    {"subagent_spawn", "subagent_message", "remote_message_user"}
)


class TheBuiltinToolsAreRegisteredInOnePlace(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        prev = os.environ.get("YVSAI_HOME")
        os.environ["YVSAI_HOME"] = self.tmp.name
        self.addCleanup(lambda: _restore_home(prev))
        import importlib

        from yvsai import paths

        importlib.reload(paths)
        # Every hook the pass sets, by the list read off the pass
        # itself.
        from tests import replhooks

        replhooks.keep(self)

    def _isolate(self, obj, attr) -> None:
        had = attr in vars(obj)
        prev = getattr(obj, attr, None)

        def restore():
            if had:
                setattr(obj, attr, prev)
            elif attr in vars(obj):
                delattr(obj, attr)

        self.addCleanup(restore)

    def _registered_by_the_builtin_pass(self) -> set[str]:
        """The exact set _register_builtin_tools() adds, in isolation."""
        from yvsai.app import Repl
        from yvsai.tools.advisor import AdvisorTool
        from yvsai.tools.goal import GoalTool
        from yvsai.tools.plan import AskForApproval
        from yvsai.tools.registry import registry
        from yvsai.tools.view_media import ViewMedia
        from yvsai.tools import cron as cron_mod

        for obj, attr in (
            (AskForApproval, "show_hook"),
            (AskForApproval, "ask_hook"),
            (GoalTool, "scope_hook"),
            (GoalTool, "session_hook"),
            (ViewMedia, "media_hook"),
            (AdvisorTool, "advisor_hook"),
            (cron_mod, "on_change"),
        ):
            self._isolate(obj, attr)

        repl = Repl()
        saved = dict(registry.tools)
        self.addCleanup(lambda: registry.tools.update(saved))
        registry.tools.clear()
        try:
            repl._register_builtin_tools()
            names = set(registry.tools)
        finally:
            registry.tools.clear()
            registry.tools.update(saved)
        # carried out of the try so the assertions run against a
        # restored registry, never the emptied one
        self._pages_on = repl.pages_mem is not None
        self._repl = repl
        return names

    def test_every_always_on_tool_is_registered(self):
        names = self._registered_by_the_builtin_pass()
        missing = ALWAYS_ON - names
        self.assertEqual(
            missing, set(), f"a built-in group went missing: {missing}"
        )

    def test_memory_registers_when_memory_is_available(self):
        names = self._registered_by_the_builtin_pass()
        if self._pages_on:
            self.assertIn("memory_write", names)
        else:
            self.skipTest("memory did not open in this sandbox")

    def test_it_does_not_register_agent_or_telegram_tools(self):
        names = self._registered_by_the_builtin_pass()
        leaked = NOT_BUILTIN & names
        self.assertEqual(
            leaked, set(), f"these must register elsewhere: {leaked}"
        )

    def test_the_goal_check_is_handed_this_session(self):
        """The goal check's commands meet this session's plugin hooks
        (`goalcheck._hooks_first`) only if the goal tool can find it: a hook
        pointing nowhere is a check no PreToolUse hook ever sees."""
        from yvsai.tools.goal import GoalTool

        self._registered_by_the_builtin_pass()
        self.assertIs(GoalTool()._session(), self._repl)


if __name__ == "__main__":
    unittest.main()
