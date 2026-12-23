"""A privileged command never fails on the clock."""

from __future__ import annotations

import inspect
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.tools import builtin, sudo  # noqa: E402


class TheAskpassEnvironmentReachesTheChild(unittest.TestCase):
    """Sudo -A with no SUDO_ASKPASS cannot ask, and fails saying a password is
    required."""

    def test_run_or_detach_takes_and_merges_it(self):
        sig = inspect.signature(builtin.run_or_detach)
        self.assertIn("env_extra", sig.parameters)

    def test_the_rewrite_is_what_supplies_it(self):
        line, env = sudo.rewrite_line("sudo apt install libreoffice")
        self.assertIn("-A", line)
        self.assertIn("-k", line)
        self.assertIn("SUDO_ASKPASS", env)

    def test_an_ordinary_line_carries_nothing(self):
        line, env = sudo.rewrite_line("ls -la")
        self.assertEqual((line, env), ("ls -la", {}))


class ThePrivilegedBranch(unittest.TestCase):
    """Read off the source: the branch exists and takes the other path."""

    def setUp(self):
        from yvsai import app

        self.src = inspect.getsource(app.Repl.shell)

    def test_it_detaches_rather_than_timing_out(self):
        self.assertIn("run_or_detach", self.src)
        self.assertIn("env_extra=extra_env", self.src)

    def test_the_timeout_message_is_not_on_that_path(self):
        # `timed out after 120s` still answers an ordinary !command;
        # what must not happen is a sudo command reaching it.
        _, _, after = self.src.partition("if extra_env:")
        privileged, _, _ = after.partition("else:")
        code = "\n".join(
            ln
            for ln in privileged.splitlines()
            if not ln.lstrip().startswith("#")
        )
        self.assertNotIn("timed out", code)
        self.assertIn("run_or_detach", code)
        self.assertIn("job", code)


if __name__ == "__main__":
    unittest.main()
