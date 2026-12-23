"""A parked tool is given its way to ask, like a loaded one."""

from __future__ import annotations

import unittest
from unittest import mock

from tests.test_screen_act import (
    Hook,
    keep_approvals,
    mode,
    restore_hooks,
    standard,
)
from tests import replhooks
from yvsai.core import backend, sandbox
from yvsai.core.session import Session
from yvsai.tools import permissions
from yvsai.tools.builtin import BUILTIN_TOOLS
from yvsai.tools.registry import KIT_CORE, registry
from yvsai.tools.screen import SCREEN_TOOLS, _ScreenTool

_MISSING = object()
_SANDBOX = ("mode", "extra_roots", "extra_reads", "delegation", "hide")
_APPROVALS = ("trust_read_only", "unattended", "session_mode", "session_yolo")


class _Booted(unittest.TestCase):
    """The registry as boot leaves it, every shared thing put back."""

    def setUp(self):
        r = registry
        tools, parked = dict(r.tools), dict(r.parked)
        unparked, count = set(r.unparked), r.kit_defer_count
        enabled = r.tools_enabled

        def put_back():
            r.tools.clear()
            r.tools.update(tools)
            r.parked.clear()
            r.parked.update(parked)
            r.unparked.clear()
            r.unparked.update(unparked)
            r.kit_defer_count = count
            r.tools_enabled = enabled

        self.addCleanup(put_back)
        # install_approval_hook writes these process-wide: put them
        # back.
        sb = {k: getattr(sandbox, k) for k in _SANDBOX}
        self.addCleanup(
            lambda: [setattr(sandbox, k, v) for k, v in sb.items()]
        )
        a = permissions.approvals
        ap = {k: getattr(a, k) for k in _APPROVALS}
        self.addCleanup(lambda: [setattr(a, k, v) for k, v in ap.items()])
        self.kit = [*BUILTIN_TOOLS, *SCREEN_TOOLS]
        for tl in self.kit:
            for name in ("approval_hook", "dangerous", "_declared_dangerous"):
                was = tl.__dict__.get(name, _MISSING)
                self.addCleanup(self._restore, tl, name, was)
        r.tools.clear()
        r.parked.clear()
        r.unparked.clear()
        for tl in self.kit:
            r.add_tool(tl)

    @staticmethod
    def _restore(tl, name, was):
        if was is _MISSING:
            tl.__dict__.pop(name, None)
        else:
            tl.__dict__[name] = was

    def boot(self, settings=None, prompt=None) -> Session:
        """refresh_mcp_tools as boot calls it: attach (which parks), then
        install_approval_hook."""
        s = Session()
        s.settings.update(settings or {})
        if prompt is not None:
            s.approval_prompt = prompt
        builtins = [n for n in registry.tools if "__" not in n]
        # The session's own setting, which `refresh_mcp_tools` puts in
        # force BEFORE `attach` parks.
        s.settings["kit_defer_count"] = len(builtins) - 1
        s.refresh_mcp_tools()
        for name in ("screen_act", "screen_open", "screen_look"):
            self.assertIn(name, registry.parked, "nothing parked")
            self.assertNotIn(name, registry.tools)
        return s

    def tool(self, name):
        return registry.tools.get(name) or registry.parked[name]


def _through(hook, session) -> bool:
    """Whether `hook` asks through `session`'s own prompt."""
    return getattr(hook, "func", hook) == session.approval_prompt


class AParkedToolHasItsHook(_Booted):
    def test_loaded_later_it_asks_through_the_session(self):
        s = self.boot()
        loaded = registry.unpark(["screen_act", "screen_open"])
        self.assertEqual(
            sorted(t.name for t in loaded), ["screen_act", "screen_open"]
        )
        for tl in loaded:
            with self.subTest(tool=tl.name):
                self.assertTrue(_through(tl.approval_hook, s), tl.name)

    def test_every_tool_that_carries_a_hook_has_one(self):
        s = self.boot()
        carriers = [
            tl
            for tl in [*registry.tools.values(), *registry.parked.values()]
            if hasattr(tl, "approval_hook")
        ]
        self.assertTrue(
            any(tl.name not in KIT_CORE for tl in carriers), carriers
        )
        for tl in carriers:
            with self.subTest(tool=tl.name):
                self.assertIsNotNone(tl.approval_hook)
                self.assertTrue(_through(tl.approval_hook, s), tl.name)

    def test_control_a_core_tool_had_its_hook_and_has_it(self):
        s = self.boot()
        bash = registry.tools["bash"]
        self.assertEqual(bash.approval_hook, s.approval_prompt)

    def test_control_no_screen_is_still_nobody_to_ask(self):
        """A session with no screen answers every prompt UNANSWERED (the base
        `Session.approval_prompt`); the parked tool now reaches it, and it says
        what it always said."""
        s = self.boot()
        self.assertIsNone(s.screen)
        self.assertTrue(permissions.approvals.unattended)
        (act,) = registry.unpark(["screen_act"])
        self.assertEqual(act.approval_hook("x", "y"), permissions.UNANSWERED)


class ThroughTheTool(_Booted):
    def setUp(self):
        super().setUp()
        restore_hooks(self)
        keep_approvals(self)
        p = mock.patch.object(backend, "is_local", return_value=True)
        p.start()
        self.addCleanup(p.stop)
        _ScreenTool.hosted_hook = staticmethod(lambda: False)
        self.s, self.t, self.d = standard(self)

    def test_a_send_after_the_boots_order_reaches_the_card(self):
        card = Hook("deny")
        self.boot(prompt=card)
        (act,) = registry.unpark(["screen_act"])
        mode("yolo")
        out = act.run(act="press", element="e1")
        self.assertNotIn("no interactive session to ask", out)
        self.assertEqual(len(card.asked), 1, out)
        self.assertEqual(out, permissions.DENIAL_MESSAGE)
        self.assertEqual(self.t.pressed, [])


class ApproveReadsReachesAParkedTool(_Booted):
    def test_on_a_parked_read_only_tool_is_gated(self):
        before = type(self.tool("session_search")).dangerous
        self.assertFalse(before)
        self.boot({"approve_reads": True})
        self.assertIn("session_search", registry.parked)
        self.assertTrue(self.tool("session_search").dangerous)

    def test_off_a_parked_tool_is_what_its_class_declared(self):
        self.boot({"approve_reads": False})
        for tl in registry.parked.values():
            with self.subTest(tool=tl.name):
                self.assertEqual(tl.dangerous, type(tl).dangerous)


def setUpModule():  # noqa: N802
    """The session hooks and the screen's stop flag as they are at import,
    whatever sorted before this module (`tests/replhooks.py`)."""
    replhooks.pristine()


class TheKitCountIsInForceBeforeTheFirstPark(_Booted):
    """`kit_defer_count` was applied by `install_approval_hook`, one line after
    `attach` had parked the kit at whatever the count was before."""

    def session(self, count):
        s = Session()
        if count is not None:
            s.settings["kit_defer_count"] = count
        return s

    def test_a_count_above_the_kit_parks_nothing_at_boot(self):
        builtins = [n for n in registry.tools if "__" not in n]
        registry.kit_defer_count = len(builtins) - 1
        s = self.session(len(builtins) + 50)
        s.refresh_mcp_tools()
        self.assertEqual(registry.kit_defer_count, len(builtins) + 50)
        self.assertEqual(dict(registry.parked), {})
        for name in ("screen_act", "screen_open", "screen_look"):
            self.assertIn(name, registry.tools)

    def test_the_control_a_count_below_the_kit_still_parks(self):
        builtins = [n for n in registry.tools if "__" not in n]
        registry.kit_defer_count = len(builtins) + 50
        s = self.session(len(builtins) - 1)
        s.refresh_mcp_tools()
        for name in ("screen_act", "screen_open", "screen_look"):
            self.assertIn(name, registry.parked)

    def test_unset_is_the_registrys_own_default(self):
        from yvsai.tools.registry import KIT_DEFER_COUNT

        registry.kit_defer_count = 3
        s = self.session(None)
        s.settings.pop("kit_defer_count", None)
        s.refresh_mcp_tools()
        self.assertEqual(registry.kit_defer_count, KIT_DEFER_COUNT)


if __name__ == "__main__":
    unittest.main()
