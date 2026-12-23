"""A read-only agent, refused at the door."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.tools import permissions  # noqa: E402
from yvsai.tools.registry import registry  # noqa: E402


class _Read(unittest.TestCase):
    def setUp(self):
        self.addCleanup(
            setattr,
            permissions.approvals,
            "read_role",
            permissions.approvals.read_role,
        )
        permissions.approvals.read_role = True


class _Dangerous:
    name = "write_file"
    dangerous = True


class _Reader:
    name = "read_file"
    dangerous = False


class ActingToolsAreRefused(_Read):
    def test_a_dangerous_tool_is_refused_with_the_read_words(self):
        why = permissions.read_refusal("write_file", _Dangerous())
        self.assertTrue(why and why.startswith("BLOCKED"), why)
        self.assertIn("reads only", why)
        self.assertIn("what should change and where", why)

    def test_a_reader_is_let_through(self):
        self.assertIsNone(permissions.read_refusal("read_file", _Reader()))

    def test_bash_decides_per_command_not_here(self):
        # bash is in PLAN_ALLOWED for the same reason: the command is
        # the unit, and check() is the only thing that can read it.
        self.assertIsNone(permissions.read_refusal("bash", _Dangerous()))

    def test_off_nothing_is_refused(self):
        permissions.approvals.read_role = False
        self.assertIsNone(permissions.read_refusal("write_file", _Dangerous()))


class ShellCommandsAreJudgedByEffect(_Read):
    def test_a_write_is_blocked(self):
        v = permissions.approvals.check("echo hi > out.txt")
        self.assertFalse(v.allowed)
        self.assertIn("reads only", str(v.reason))
        self.assertIn("BLOCKED", str(v.reason))

    def test_a_read_runs_without_asking(self):
        v = permissions.approvals.check("ls -la")
        self.assertTrue(v.allowed, v)

    def test_it_sits_ahead_of_the_bypasses(self):
        # A role /yolo can switch off is not a role.
        prev = permissions.approvals.session_yolo
        self.addCleanup(setattr, permissions.approvals, "session_yolo", prev)
        permissions.approvals.session_yolo = True
        v = permissions.approvals.check("rm -f out.txt")
        self.assertFalse(v.allowed)


class TheDoorIsDispatch(_Read):
    def test_dispatch_refuses_before_the_tool_runs(self):
        ran = []

        class T:
            name = "zz_write_probe"
            dangerous = True
            description = "probe"
            parameters = {"type": "object", "properties": {}}

            def schema(self):
                return {"type": "function", "function": {"name": self.name}}

            def run(self, **kw):
                ran.append(1)
                return "wrote"

        saved = dict(registry.tools)
        self.addCleanup(
            lambda: (registry.tools.clear(), registry.tools.update(saved))
        )
        registry.add_tool(T())
        out = registry.dispatch("zz_write_probe", "{}")
        self.assertIn("reads only", out)
        self.assertEqual(ran, [])


if __name__ == "__main__":
    unittest.main()
