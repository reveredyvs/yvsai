"""A per-workspace salt at the very front of the system prompt."""

from __future__ import annotations

import os
import time
import unittest

from yvsai import app as app_mod
from yvsai.tools import registry

SALT_ENV = "YVSAI_PREFIX_SALT"


def _stub():
    """The real `_system_blocks` bound to a stub, the way test_prompt and
    test_memory_wiring both drive it."""

    class Stub:
        system_prompt = "You are helpful."
        _started_at = time.time()
        _scope = "tests"
        pages_mem = None
        _goal_scope = staticmethod(lambda: "session/tests")
        _env_block = app_mod.Repl._env_block
        _system_blocks = app_mod.Repl._system_blocks

    return Stub()


class SaltCase(unittest.TestCase):
    def setUp(self):
        self._was = getattr(registry, "tools_enabled", False)
        registry.tools_enabled = True
        self.addCleanup(setattr, registry, "tools_enabled", self._was)
        self._old = os.environ.get(SALT_ENV)
        self.addCleanup(self.restore)

    def restore(self):
        if self._old is None:
            os.environ.pop(SALT_ENV, None)
        else:
            os.environ[SALT_ENV] = self._old

    def blocks(self, salt=None):
        if salt is None:
            os.environ.pop(SALT_ENV, None)
        else:
            os.environ[SALT_ENV] = salt
        return list(_stub()._system_blocks())


class TestTheSalt(SaltCase):
    def test_with_no_salt_the_prompt_is_what_it_always_was(self):
        """The CLI must not notice."""
        self.assertEqual(self.blocks(), self.blocks())
        self.assertNotIn("workspace", self.blocks()[0][:60])

    def test_a_salt_goes_at_the_very_front(self):
        """In front of soul, because everything after the first differing byte
        is already a different cache lineage."""
        self.assertIn("w-abc123", self.blocks("w-abc123")[0])

    def test_two_workspaces_do_not_share_a_prefix(self):
        self.assertNotEqual(self.blocks("w-one")[0], self.blocks("w-two")[0])

    def test_the_same_workspace_keeps_its_own_cache(self):
        self.assertEqual(self.blocks("w-one")[0], self.blocks("w-one")[0])

    def test_it_adds_exactly_one_block(self):
        self.assertEqual(len(self.blocks("w-one")), len(self.blocks()) + 1)

    def test_everything_below_it_is_unchanged(self):
        self.assertEqual(self.blocks("w-one")[1:], self.blocks())

    def test_an_empty_or_blank_salt_is_no_salt(self):
        """An orchestrator that exported the variable without a value must not
        put an empty marker in front of every prompt."""
        self.assertEqual(self.blocks(""), self.blocks())
        self.assertEqual(self.blocks("   "), self.blocks())


class TestAChildSharesItsWorkspacesLineage(SaltCase):
    def test_a_minimal_child_prompt_stays_minimal_with_a_salt_set(self):
        """A child gets HARNESS plus its brief, not the expensive blocks."""
        from yvsai.core import child

        os.environ[SALT_ENV] = "w-one"
        src = __import__("inspect").getsource(child)
        self.assertNotIn(SALT_ENV, src, "the child reads the salt directly")


if __name__ == "__main__":
    unittest.main()
