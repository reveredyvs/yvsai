"""The advisor is in the prompt and the tool list only while it is on."""

from __future__ import annotations

import inspect
import io
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace as NS

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.core.params import ADVISOR_RULES, HARNESS  # noqa: E402
from yvsai.core.session import Session  # noqa: E402


class TheRulesLiveBesideHarness(unittest.TestCase):
    def test_harness_no_longer_names_the_advisor(self):
        self.assertNotIn("advisor", HARNESS.lower())

    def test_the_rules_name_both_modes(self):
        low = ADVISOR_RULES.lower()
        for w in ("advisor", "advise", "critic"):
            self.assertIn(w, low)

    def test_the_three_rules_from_the_binary(self):
        low = ADVISOR_RULES.lower()
        self.assertIn("durable", low)  # make the work durable first
        self.assertIn("once more", low)  # reconcile, do not switch silently
        self.assertIn("short step", low)  # not on a reactive step

    def test_no_vendor_or_model_names(self):
        low = ADVISOR_RULES.lower()
        for w in (
            "claude",
            "openai",
            "gpt",
            "anthropic",
            "gemini",
            "deepseek",
        ):
            self.assertNotIn(w, low)

    def test_the_assembly_appends_them_only_when_on(self):
        src = inspect.getsource(Session._system_blocks)
        self.assertIn("ADVISOR_RULES", src)
        self.assertIn("advisor_on(", src)
        self.assertGreater(
            src.index("ADVISOR_RULES"), src.index("parts.append(HARNESS)")
        )


class TheBlocksRenderOnABareStub(unittest.TestCase):
    """The suite binds `_env_block` and `_system_blocks` onto objects carrying
    `_started_at` and little else (test_time, test_prefix_salt, test_roster,
    test_memory_wiring)."""

    def test_the_env_block_needs_no_advisor_method(self):
        import time

        class Stub:
            _started_at = time.time()
            _env_block = Session._env_block

        self.assertIn("Advisor: on", Stub()._env_block())

    def test_the_system_blocks_need_none_either(self):
        import time

        from yvsai.core.params import ADVISOR_RULES as rules
        from yvsai.tools.registry import registry

        # HARNESS, and the rules under it, ride only while tools are
        # on.
        self.addCleanup(
            setattr, registry, "tools_enabled", registry.tools_enabled
        )
        registry.tools_enabled = True

        class Stub:
            system_prompt = "You are helpful."
            _started_at = time.time()
            _scope = "tests"
            pages_mem = None
            _goal_scope = staticmethod(lambda: "session/tests")
            _env_block = Session._env_block
            _system_blocks = Session._system_blocks

        self.assertIn(rules, Stub()._system_blocks())


class TheEnvironmentSaysWhatIsConsulted(unittest.TestCase):
    def _block(self, **settings):
        s = Session()
        s.settings = {**s.settings, **settings}
        return s._env_block()

    def test_on_names_the_model_and_effort(self):
        b = self._block(
            advisor_enabled=True, advisor_model="p:m", advisor_effort="high"
        )
        self.assertIn("Advisor: on", b)
        self.assertIn("p:m", b)
        self.assertIn("high", b)

    def test_on_with_no_model_says_the_workers_own(self):
        b = self._block(advisor_enabled=True, advisor_model="")
        self.assertIn("worker's own", b)

    def test_off_says_nothing(self):
        # The line's own prefix, not the word: this checkout's cwd is
        # `.worktrees/agents-advisor-peers`, and the cwd is in the
        # block.
        b = self._block(advisor_enabled=False)
        self.assertNotIn("Advisor:", b)


class TheMomentNoteFollowsTheSetting(unittest.TestCase):
    def test_silent_when_off(self):
        from yvsai.core.harness import advisor_end_note, advisor_note

        self.assertEqual(advisor_note(5, False, enabled=False), "")
        self.assertTrue(advisor_note(5, False, enabled=True))
        self.assertEqual(advisor_end_note(5, False, enabled=False), "")

    def test_the_turn_loop_passes_the_setting(self):
        src = inspect.getsource(Session._send)
        at = src.index("advisor_note(")
        self.assertIn("_advisor_on()", src[at : at + 300])


class TheCommandAddsAndRemovesTheTool(unittest.TestCase):
    def setUp(self):
        from yvsai.tools.registry import registry
        from yvsai.ui import render, theme

        self.reg = registry
        saved = dict(registry.tools)
        self.addCleanup(
            lambda: (registry.tools.clear(), registry.tools.update(saved))
        )
        from yvsai.store import settings as store

        self.addCleanup(setattr, store, "save_settings", store.save_settings)
        store.save_settings = lambda s: None
        self.buf = io.StringIO()
        self.addCleanup(render.set_sink, render._sink)
        render.set_sink(self.buf)
        self.t = theme.get("fool")

    def _app(self, **settings):
        return NS(t=self.t, screen=None, settings=dict(settings))

    def test_off_removes_it(self):
        from yvsai.commands.advisor import cmd_advisor
        from yvsai.tools.advisor import AdvisorTool

        self.reg.add_tool(AdvisorTool())
        app = self._app(advisor_enabled=True)
        cmd_advisor(app, "off")
        self.assertNotIn("advisor", self.reg.tools)
        self.assertFalse(app.settings["advisor_enabled"])

    def test_on_adds_it(self):
        from yvsai.commands.advisor import cmd_advisor

        self.reg.tools.pop("advisor", None)
        app = self._app(advisor_enabled=False)
        cmd_advisor(app, "on")
        self.assertIn("advisor", self.reg.tools)
        self.assertTrue(app.settings["advisor_enabled"])


class BootFollowsTheSetting(unittest.TestCase):
    def test_the_registration_is_conditional(self):
        from yvsai.app import Repl

        src = inspect.getsource(Repl._register_builtin_tools)
        at = src.index("registry.add_tool(_Advisor())")
        self.assertIn("_advisor_on()", src[max(0, at - 200) : at])


if __name__ == "__main__":
    unittest.main()
