"""The plan-first gate: a child must set a todo before it ACTS."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path


class _ChildRegistry(unittest.TestCase):
    def setUp(self):
        from yvsai.core import agents, child
        from yvsai.core.todo import Todo
        from yvsai.store.memory_pages import Memory
        from yvsai.tools.registry import registry

        _memdir = tempfile.mkdtemp(prefix="yvsai-plangate-")
        self.addCleanup(_rmtree, _memdir)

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

        self.registry = registry
        self.repl = _FakeRepl()
        saved = dict(registry.tools)
        saved_enabled = registry.tools_enabled
        # Tear the gate down too, or it blocks acting tools in every
        # later test in this interpreter (the singleton is
        # process-global).
        self.addCleanup(
            lambda: (
                registry.tools.clear(),
                registry.tools.update(saved),
                setattr(registry, "tools_enabled", saved_enabled),
                setattr(registry, "plan_gate", None),
            )
        )
        registry.tools.clear()
        registry.plan_gate = None
        spec = agents.Spec(id="pg", goal="g", parent="p", depth=1)
        child._register(self.repl, spec)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def _blocked(self, result: str) -> bool:
        # Exactly the test app.py's loop applies to decide `denied`.
        return result.lstrip().lower().startswith("blocked")


class ActingWaitsForAPlan(_ChildRegistry):
    def test_write_file_is_blocked_with_no_todo(self):
        target = str(Path(self.tmp.name) / "out.txt")
        result = self.registry.dispatch(
            "write_file", {"path": target, "content": "hi"}
        )
        self.assertTrue(self._blocked(result), result)
        self.assertFalse(Path(target).exists())

    def test_the_same_call_runs_once_a_todo_exists(self):
        target = str(Path(self.tmp.name) / "out.txt")
        args = {"path": target, "content": "hi"}
        first = self.registry.dispatch("write_file", args)
        self.assertTrue(self._blocked(first))
        # Plan, then act.
        self.repl.todo.write([{"text": "do the thing", "state": "doing"}])
        second = self.registry.dispatch("write_file", args)
        self.assertFalse(self._blocked(second), second)
        self.assertTrue(Path(target).exists())

    def test_the_refusal_states_its_remedy(self):
        result = self.registry.dispatch(
            "write_file", {"path": "x", "content": "y"}
        )
        self.assertIn("todo", result.lower())


class ReadingAndPlanningNeverWait(_ChildRegistry):
    def test_read_file_is_not_gated(self):
        src = Path(self.tmp.name) / "src.txt"
        src.write_text("the parser")
        # No todo set, yet a read goes straight through.
        result = self.registry.dispatch("read_file", {"path": str(src)})
        self.assertFalse(self._blocked(result), result)
        self.assertIn("parser", result)

    def test_skill_load_is_not_gated(self):
        # The trap the deny-list avoids: the skills index says "call
        # skill_load FIRST", so blocking it pre-todo would be two
        # harness voices at odds.
        result = self.registry.dispatch("skill_load", {"name": "nope"})
        self.assertFalse(self._blocked(result), result)

    def test_the_todo_tool_itself_is_never_gated(self):
        result = self.registry.dispatch(
            "todo", {"items": [{"text": "a", "state": "doing"}]}
        )
        self.assertFalse(self._blocked(result), result)


class WhatCountsAsActing(_ChildRegistry):
    def test_the_classifier_splits_acting_from_reading(self):
        from yvsai.core.child import _is_acting

        tools = self.registry.tools
        # dangerous → acting (bash, write_file, edit_file, fetch,
        # web_search)
        for name in ("bash", "write_file", "edit_file", "fetch", "web_search"):
            self.assertTrue(
                _is_acting(name, tools.get(name)), f"{name} should be acting"
            )
        # outward-but-not-dangerous, named explicitly
        for name in ("subagent_spawn", "present_file", "sudo_request"):
            self.assertTrue(
                _is_acting(name, tools.get(name)), f"{name} should be acting"
            )
        # reading / planning → never acting
        for name in (
            "read_file",
            "grep",
            "glob",
            "skill_load",
            "memory_read",
            "todo",
            "goal",
        ):
            self.assertFalse(
                _is_acting(name, tools.get(name)), f"{name} is not acting"
            )


if __name__ == "__main__":
    unittest.main()


def _rmtree(p):
    import shutil

    shutil.rmtree(p, ignore_errors=True)
