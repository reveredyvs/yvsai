"""The fence, stated up front rather than learned by being refused."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.core import sandbox  # noqa: E402
from yvsai.core.session import Session  # noqa: E402


class _Env(unittest.TestCase):
    def setUp(self):
        self.prev = (sandbox.mode, sandbox.extra_roots)
        self.addCleanup(self._restore)
        self.s = Session()

    def _restore(self):
        sandbox.mode, sandbox.extra_roots = self.prev

    def block(self, mode: str, extra: str = "~/.cache") -> str:
        sandbox.mode = mode
        sandbox.extra_roots = extra if mode == "workspace" else ""
        return self.s._env_block()


class OffSaysNothing(unittest.TestCase):
    """The control that matters most: the line must not fire on the stock
    install, where it would cost every request a fact about a fence that is not
    there."""

    def setUp(self):
        self.prev = sandbox.mode
        self.addCleanup(setattr, sandbox, "mode", self.prev)

    def test_no_fence_text_when_off(self):
        sandbox.mode = "off"
        block = Session()._env_block()
        low = block.lower()
        self.assertNotIn("sandbox", low)
        self.assertNotIn("fence", low)
        self.assertNotIn("writable", low)


class TheFenceIsNamedWhenItIsOn(_Env):
    def test_workspace_says_where_writes_are_allowed(self):
        block = self.block("workspace").lower()
        self.assertIn("sandbox", block)
        # Root-agnostic: the working directory and scratch, not
        # embedded paths, because roots_for varies with the call's cwd
        # and mkdirs.
        self.assertIn("working directory", block)
        self.assertNotIn("roots_for", block)

    def test_readonly_says_nothing_is_writable_from_a_tool(self):
        block = self.block("readonly").lower()
        self.assertIn("sandbox", block)
        self.assertTrue("not" in block and "writ" in block)

    def test_workspace_says_reads_are_fenced_too(self):
        low = self.block("workspace").lower()
        self.assertIn("read", low)
        self.assertIn("refused", low)
        self.assertNotIn("reads run freely", low)
        self.assertNotIn("system directories", low)
        self.assertIn("sandbox_read", low)

    def test_readonly_still_says_reads_run(self):
        low = self.block("readonly").lower()
        self.assertIn("reads run freely", low)


class TheShellHalfKeysOnTheKernelNotTheMode(_Env):
    """`mode == "workspace"` does not mean shell writes are fenced."""

    def _no_kernel(self):
        # Neither Landlock nor a namespace: wrap() returns argv
        # unchanged.
        self._sa = sandbox.available
        self._sb = sandbox.bwrap_available
        sandbox.available = lambda: False
        sandbox.bwrap_available = lambda: False
        self.addCleanup(setattr, sandbox, "available", self._sa)
        self.addCleanup(setattr, sandbox, "bwrap_available", self._sb)

    def _has_kernel(self):
        self._sa = sandbox.available
        self._sb = sandbox.bwrap_available
        sandbox.available = lambda: True
        sandbox.bwrap_available = lambda: True
        self.addCleanup(setattr, sandbox, "available", self._sa)
        self.addCleanup(setattr, sandbox, "bwrap_available", self._sb)

    def test_no_kernel_support_says_the_shell_is_not_fenced(self):
        self._no_kernel()
        block = self.block("workspace").lower()
        # The in-process half still holds (writable() keys on mode), so
        # the note is present
        self.assertIn("sandbox", block)
        self.assertIn("not kernel-fenced", block)

    def test_with_kernel_support_the_shell_is_named_as_fenced(self):
        self._has_kernel()
        block = self.block("workspace").lower()
        self.assertIn("shell", block)
        self.assertNotIn("not kernel-fenced", block)


class ItReflectsAChangeWithNoOtherRefresh(_Env):
    def test_the_block_is_rebuilt_from_live_state(self):
        # The premise test_mode_in_prompt runs on
        sandbox.mode = "off"
        first = Session()._env_block().lower()
        self.assertNotIn("sandbox", first)
        sandbox.mode = "workspace"
        sandbox.extra_roots = "~/.cache"
        second = Session()._env_block().lower()
        self.assertIn("sandbox", second)


if __name__ == "__main__":
    unittest.main()
