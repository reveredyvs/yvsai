"""`approve_reads` asks before a read; it does not turn a read into an act."""

from __future__ import annotations

from unittest import mock

from tests import replhooks
from tests.test_parked_hook import _Booted
from yvsai.tools import permissions
from yvsai.tools.registry import Tool, registry


def setUpModule():  # noqa: N802
    replhooks.pristine()


class _Quiet(Tool):
    """Declares itself harmless and is not one of the five read tools."""

    name = "quiet_probe"
    description = "a stand-in"
    dangerous = False

    def run(self, **kw):
        return "ok"


class _Loud(Tool):
    name = "loud_probe"
    description = "a stand-in"
    dangerous = True

    def run(self, **kw):
        return "ok"


class _Set(_Booted):
    def setUp(self):
        super().setUp()
        self.quiet, self.loud = _Quiet(), _Loud()
        registry.add_tool(self.quiet)
        registry.add_tool(self.loud)
        a = permissions.approvals
        self.addCleanup(setattr, a, "read_role", a.read_role)

    def plan(self):
        permissions.approvals.session_mode = "plan"
        permissions.approvals.session_yolo = False


class OnAsksBeforeARead(_Set):
    def test_the_control_a_read_is_gated_while_it_is_on(self):
        self.boot({"approve_reads": True})
        self.assertTrue(self.tool("read_file").dangerous)
        self.assertTrue(self.quiet.dangerous)

    def test_plan_mode_still_reads(self):
        self.boot({"approve_reads": True})
        self.plan()
        for name in ("read_file", "grep", "glob", "list_dir"):
            with self.subTest(tool=name):
                self.assertIsNone(
                    permissions.plan_refusal(name, self.tool(name))
                )

    def test_and_a_read_there_asks_as_it_does_in_manual(self):
        self.boot({"approve_reads": True})
        self.plan()
        v = permissions.approvals.check_tool_verdict("read_file", "a.py")
        self.assertFalse(v.allowed)
        self.assertTrue(v.needs_prompt)

    def test_and_still_refuses_what_acts(self):
        """The control: the promotion did not make everything a read."""
        self.boot({"approve_reads": True})
        self.plan()
        self.assertEqual(
            permissions.plan_refusal("write_file", self.tool("write_file")),
            permissions.PLAN_TOOL_MESSAGE,
        )
        self.assertEqual(
            permissions.plan_refusal("loud_probe", self.loud),
            permissions.PLAN_TOOL_MESSAGE,
        )

    def test_a_read_role_agent_still_reads(self):
        self.boot({"approve_reads": True})
        permissions.approvals.read_role = True
        self.assertIsNone(
            permissions.read_refusal("read_file", self.tool("read_file"))
        )
        self.assertEqual(
            permissions.read_refusal("write_file", self.tool("write_file")),
            permissions.READ_TOOL_MESSAGE,
        )


class OffRestoresWhatEachToolDeclared(_Set):
    def test_a_harmless_tool_stops_asking(self):
        s = self.boot({"approve_reads": True})
        self.assertTrue(self.quiet.dangerous)
        s.settings["approve_reads"] = False
        s.install_approval_hook()
        self.assertFalse(self.quiet.dangerous)
        self.assertFalse(self.tool("read_file").dangerous)

    def test_a_tool_that_declared_itself_gated_stays_gated(self):
        s = self.boot({"approve_reads": True})
        s.settings["approve_reads"] = False
        s.install_approval_hook()
        self.assertTrue(self.loud.dangerous)
        self.assertTrue(self.tool("write_file").dangerous)

    def test_on_twice_then_off_is_still_what_was_declared(self):
        """The first walk must not mistake its own promotion for a declaration."""
        s = self.boot({"approve_reads": True})
        s.install_approval_hook()
        s.settings["approve_reads"] = False
        s.install_approval_hook()
        self.assertFalse(self.quiet.dangerous)

    def test_a_flag_set_on_the_object_is_what_comes_back(self):
        odd = _Loud()
        odd.name = "odd_probe"
        odd.dangerous = False
        registry.add_tool(odd)
        s = self.boot({"approve_reads": True})
        self.assertTrue(odd.dangerous)
        s.settings["approve_reads"] = False
        s.install_approval_hook()
        self.assertFalse(odd.dangerous)

    def test_never_on_changes_nothing(self):
        """Asked as "the same as before the walk" and not "absent"."""
        tools = (self.quiet, self.loud, self.tool("read_file"))
        before = [dict(vars(tl)) for tl in tools]
        self.boot({"approve_reads": False})
        self.assertFalse(self.quiet.dangerous)
        self.assertTrue(self.loud.dangerous)
        for tl, was in zip(tools, before, strict=True):
            with self.subTest(tool=tl.name):
                for name in ("dangerous", "_declared_dangerous"):
                    self.assertEqual(
                        vars(tl).get(name, "absent"), was.get(name, "absent")
                    )

    def test_off_leaves_nothing_behind_on_the_tool(self):
        """What was remembered is for as long as the tool is promoted."""
        s = self.boot({"approve_reads": True})
        self.assertIn("_declared_dangerous", vars(self.quiet))
        s.settings["approve_reads"] = False
        s.install_approval_hook()
        for tl in (self.quiet, self.loud, self.tool("read_file")):
            with self.subTest(tool=tl.name):
                self.assertNotIn("_declared_dangerous", vars(tl))
                self.assertNotIn("dangerous", vars(tl))


class TheSettingIsInForceWhenItIsTyped(_Set):
    """`/set approve_reads on` wrote the file and reached no tool: the
    promotion is done by a walk, and the walk ran at boot, on `/tools` and on a
    provider switch."""

    def set(self, s, value):
        from yvsai.commands.config import cmd_set
        from yvsai.ui import render

        prev = render._sink
        render.set_sink(None)
        self.addCleanup(render.set_sink, prev)
        with mock.patch(
            "yvsai.commands.config.store.save_settings", lambda *_a, **_k: None
        ):
            cmd_set(s, f"approve_reads {value}")

    def test_on_gates_a_read_at_once(self):
        s = self.boot({"approve_reads": False})
        self.assertFalse(self.tool("read_file").dangerous)
        self.set(s, "on")
        self.assertTrue(s.settings["approve_reads"])
        self.assertTrue(self.tool("read_file").dangerous)
        self.assertTrue(self.quiet.dangerous)

    def test_off_stops_asking_at_once(self):
        s = self.boot({"approve_reads": True})
        self.assertTrue(self.quiet.dangerous)
        self.set(s, "off")
        self.assertFalse(self.quiet.dangerous)
        self.assertFalse(self.tool("read_file").dangerous)
        self.assertTrue(self.loud.dangerous)

    def test_and_changes_nothing_else_the_walk_sets(self):
        s = self.boot({"approve_reads": False})
        permissions.approvals.session_mode = "plan"
        permissions.approvals.session_yolo = False
        self.set(s, "on")
        self.assertEqual(permissions.approvals.session_mode, "plan")


if __name__ == "__main__":
    import unittest

    unittest.main()
