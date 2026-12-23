"""The workflows switch and its place in `/think`."""

from __future__ import annotations

import unittest
from types import SimpleNamespace as NS

from tests.test_command_dialogs import _On, run
from tests.test_dialog import press
from yvsai.core import workflow
from yvsai.tools.registry import registry
from yvsai.ui import theme
from yvsai.ui.render import visible_len


_SAVED: dict = {}


def setUpModule():
    from yvsai.store import settings as store

    _SAVED.update(store.load_settings())


def tearDownModule():
    from yvsai.store import settings as store

    store.save_settings(dict(_SAVED))


class KeepTheRegistry(unittest.TestCase):
    """The switch moves the one registry there is, so each test puts it back as
    it found it."""

    def setUp(self):
        tools, parked = dict(registry.tools), dict(registry.parked)
        unparked = set(registry.unparked)

        def restore():
            registry.tools.clear()
            registry.tools.update(tools)
            registry.parked.clear()
            registry.parked.update(parked)
            registry.unparked.clear()
            registry.unparked.update(unparked)

        self.addCleanup(restore)

    def app(self, value="on"):
        return NS(
            settings={"workflows": value},
            t=theme.get("fool", "night"),
            screen=None,
        )

    def offered(self) -> bool:
        return "workflow_run" in registry.tools or (
            "workflow_run" in registry.parked
        )


class TheStates(KeepTheRegistry):
    def test_three_states_and_on_by_default(self):
        from yvsai.core import params

        p = params.ALL["workflows"]
        self.assertEqual(tuple(p.choices), ("off", "on", "ultrawork"))
        self.assertEqual(p.default, "on")
        self.assertEqual(workflow.mode({}), "on")
        self.assertEqual(
            workflow.mode({"workflows": "ULTRAWORK"}), "ultrawork"
        )
        self.assertEqual(workflow.mode({"workflows": "bogus"}), "on")

    def test_tab_cycles_off_on_ultrawork(self):
        self.assertEqual(workflow.next_mode("off"), "on")
        self.assertEqual(workflow.next_mode("on"), "ultrawork")
        self.assertEqual(workflow.next_mode("ultrawork"), "off")

    def test_no_vendor_word_in_what_the_model_reads(self):
        said = [workflow.ULTRAWORK_LINE, *workflow._CHANGED.values()]
        for text in said:
            low = text.lower()
            for word in ("claude", "ultracode", "anthropic", "openai"):
                self.assertNotIn(word, low, text)


class SetMode(KeepTheRegistry):
    def test_off_takes_the_tool_away_and_on_puts_it_back(self):
        from yvsai.tools.workflow_tool import WorkflowRun

        registry.add_tool(WorkflowRun())
        app = self.app("on")
        self.assertTrue(workflow.set_mode(app, "off"))
        self.assertEqual(app.settings["workflows"], "off")
        self.assertFalse(self.offered())
        self.assertTrue(workflow.set_mode(app, "on"))
        self.assertTrue(self.offered())

    def test_a_parked_or_loaded_tool_goes_too(self):
        from yvsai.tools.workflow_tool import WorkflowRun

        registry.parked["workflow_run"] = WorkflowRun()
        registry.unparked.add("workflow_run")
        workflow.set_mode(self.app("on"), "off")
        self.assertFalse(self.offered())
        self.assertNotIn("workflow_run", registry.unparked)

    def test_it_is_saved(self):
        from yvsai.store import settings as store

        app = self.app("on")
        workflow.set_mode(app, "ultrawork")
        self.assertEqual(store.load_settings().get("workflows"), "ultrawork")
        workflow.set_mode(app, "on")

    def test_a_value_that_is_not_a_state_changes_nothing(self):
        app = self.app("on")
        self.assertFalse(workflow.set_mode(app, "maybe"))
        self.assertEqual(app.settings["workflows"], "on")

    def test_the_change_is_one_set_row(self):
        from yvsai.core import changes

        app = self.app("on")
        with changes.collecting(quiet=True) as items:
            workflow.set_mode(app, "ultrawork")
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0].name, "workflows")
        self.assertEqual((items[0].old, items[0].new), ("on", "ultrawork"))
        self.assertIn("every task", items[0].meaning)

    def test_off_is_not_offered_where_agents_spawn(self):
        from yvsai.store import settings as store
        from yvsai.tools import agent

        saved = store.load_settings()
        self.addCleanup(store.save_settings, dict(saved))
        store.save_settings({**saved, "workflows": "off"})
        self.assertNotIn(
            "workflow_run", {t.name for t in agent.agent_tools(0)}
        )
        store.save_settings({**saved, "workflows": "on"})
        self.assertIn("workflow_run", {t.name for t in agent.agent_tools(0)})


class WhatTheModelIsTold(unittest.TestCase):
    def session(self, value):
        return NS(settings={"workflows": value})

    def test_every_state_says_what_it_means_and_who_moves_it(self):
        from yvsai.core import session as S

        on = S._workflows_line(self.session("on"))
        self.assertIn("workflow_run", on)
        self.assertIn("when the user asks", on)
        self.assertIn("ultrawork is off", on.lower())
        off = S._workflows_line(self.session("off"))
        self.assertIn("off", off)
        self.assertNotIn("workflow_run runs", off)
        for line in (on, off):
            self.assertIn("/workflows", line)
            self.assertIn("/think", line)

    def test_ultrawork_is_a_frozen_line(self):
        from yvsai.core import session as S

        s = self.session("ultrawork")
        self.assertIn("every task", S._workflows_line(s))
        s.settings["workflows"] = "on"
        self.assertIn("every task", S._workflows_line(s))

    def test_a_change_is_a_note_at_the_next_turn_and_once(self):
        from yvsai.core import session as S

        s = self.session("on")
        S._workflows_line(s)
        note = S.Session._workflow_note
        self.assertEqual(note(s), "")
        s.settings["workflows"] = "ultrawork"
        said = note(s)
        self.assertIn("every task", said)
        self.assertIn("system_note", said)
        self.assertEqual(note(s), "")
        s.settings["workflows"] = "off"
        self.assertIn("turned workflows off", note(s))
        self.assertIn("ultrawork is off", S._workflows_line(s).lower())

    def test_nothing_is_said_before_the_first_prompt_froze_it(self):
        from yvsai.core import session as S

        s = self.session("ultrawork")
        self.assertEqual(S.Session._workflow_note(s), "")

    def test_a_cold_point_takes_the_switch_again(self):
        from yvsai.core import session as S

        s = self.session("on")
        S._workflows_line(s)
        s.settings["workflows"] = "ultrawork"
        s._workflows_frozen = s._workflows_told = None
        self.assertIn("every task", S._workflows_line(s))
        self.assertEqual(S.Session._workflow_note(s), "")


class _Slider(_On):
    def setUp(self):
        super().setUp()
        tools, parked = dict(registry.tools), dict(registry.parked)

        def restore():
            registry.tools.clear()
            registry.tools.update(tools)
            registry.parked.clear()
            registry.parked.update(parked)

        self.addCleanup(restore)

    def open(self, value="on", **kw):
        from yvsai.core import changes

        app = self.app(_reasoning_caps=lambda: None, **kw)
        app.settings.update(think="medium", workflows=value)
        app._steps = changes.Steps()
        run("think", app)
        self.the_app = app
        return app

    def text(self) -> str:
        return "\n".join(self.grid())


class TheColumn(_Slider):
    COLS, ROWS = 80, 30

    def test_it_says_the_state_and_the_key(self):
        for value in ("off", "on", "ultrawork"):
            with self.subTest(value=value):
                self.open(value)
                text = self.text()
                self.assertIn(f"Ultrawork {value}", text)
                self.assertIn("Tab to toggle", text)
                self.sc.dialog.close()

    def test_the_word_takes_the_states_tone(self):
        want = {
            "off": "class:card.note",
            "on": "class:card.pick",
            "ultrawork": "class:status.warn",
        }
        for value, style in want.items():
            with self.subTest(value=value):
                self.open(value)
                frags = self.sc.dialog._body()
                self.assertIn((style, value), frags)
                self.sc.dialog.close()

    def test_the_ultrawork_line_is_under_the_levels_only_in_ultrawork(self):
        from yvsai.commands import config

        self.open("ultrawork")
        grid = self.grid()
        rule = next(i for i, r in enumerate(grid) if "▲" in r)
        # The rule, the levels, then the line.
        self.assertIn(config.ULTRAWORK_UNDER, grid[rule + 2])
        self.sc.dialog.close()
        self.open("on")
        self.assertNotIn(config.ULTRAWORK_UNDER, self.text())

    def test_tab_cycles_through_set_mode(self):
        self.open("off")
        press(self.sc, "tab")
        self.assertEqual(self.the_app.settings["workflows"], "on")
        self.assertIn("Ultrawork on", self.text())
        press(self.sc, "tab")
        self.assertEqual(self.the_app.settings["workflows"], "ultrawork")
        self.assertIn("Ultrawork ultrawork", self.text())
        press(self.sc, "tab")
        self.assertEqual(self.the_app.settings["workflows"], "off")
        # Tab moves the switch and never the level, and sends no line.
        self.assertEqual(self.sc.dialog.current().key, "medium")
        self.assertEqual(self.sent, [])

    def test_its_presses_are_one_net_change_when_the_panel_closes(self):
        app = self.open("on")
        press(self.sc, "tab", "tab")  # on → ultrawork → off
        self.sc.dialog.close()
        net = app._steps.settle(False)
        self.assertEqual(
            [(c.name, c.old, c.new) for c in net], [("workflows", "on", "off")]
        )
        # A full turn of the cycle is no change at all.
        app = self.open("on")
        press(self.sc, "tab", "tab", "tab")
        self.sc.dialog.close()
        self.assertEqual(app._steps.settle(False), [])

    def test_the_levels_keep_their_whole_words_at_eighty(self):
        self.open("on")
        names = self.row_with(self.grid(), "minimal")
        for level in ("none", "low", "medium", "high", "xhigh", "max"):
            self.assertIn(level, names)

    def test_every_row_fits(self):
        self.open("ultrawork")
        for r in self.grid():
            self.assertLessEqual(visible_len(r.rstrip()), self.cols)


class AtSixty(TheColumn):
    COLS, ROWS = 60, 24

    def test_the_levels_keep_their_whole_words_at_eighty(self):
        pass

    def test_it_stacks_under_the_slider(self):
        self.open("ultrawork")
        grid = self.grid()
        rule = next(i for i, r in enumerate(grid) if "▲" in r)
        col = next(i for i, r in enumerate(grid) if "Ultrawork ultra" in r)
        self.assertGreater(col, rule + 1)
        self.assertNotIn("window too small", self.text().lower())


class Wide(_Slider):
    COLS, ROWS = 120, 30

    def test_beside_the_slider_where_the_levels_fit_whole(self):
        self.open("on")
        grid = self.grid()
        rule = self.row_with(grid, "Faster")
        self.assertIn("Smarter", rule)
        self.assertIn("Ultrawork on", rule)
        names = self.row_with(grid, "minimal")
        self.assertIn("Tab to toggle", names)


if __name__ == "__main__":
    unittest.main()
