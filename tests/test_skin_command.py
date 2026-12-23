"""`/skin` is the one door to a theme: a skin, a time of day, the ground."""

from __future__ import annotations

import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from rich.console import Console

from yvsai import commands
from yvsai.ui import render, theme
from yvsai.ui.screen import Screen, Transcript


class FakeApp:
    def __init__(self, screen=None):
        self.theme = theme.get("fool")
        self.settings = {}
        self.restyled = []
        self.screen = screen
        self._light_seen = "day"

    @property
    def t(self):
        return self.theme

    def restyle(self):
        self.restyled.append((self.theme.name, self.theme.light))
        if self.screen is not None:
            self.screen.restyle(self.theme)

    def repaint_banner(self):
        return True


class _Skin(unittest.TestCase):
    def setUp(self):
        commands.load()
        self.app = FakeApp()
        prev = render._console
        self.addCleanup(setattr, render, "_console", prev)
        import yvsai.store.settings as store

        self.saved = []
        p = mock.patch.object(
            store, "save_settings", lambda s: self.saved.append(dict(s))
        )
        p.start()
        self.addCleanup(p.stop)
        self.addCleanup(theme.set_user, {})

    def skin(self, arg: str) -> str:
        buf = io.StringIO()
        render._console = Console(file=buf, width=120, force_terminal=False)
        commands.get("skin").handler(self.app, arg)
        return buf.getvalue()


class ASkinATimeOrBoth(_Skin):
    def test_a_skin_keeps_the_time(self):
        self.skin("moon")
        self.assertEqual(
            (self.app.theme.name, self.app.theme.light), ("moon", "day")
        )
        self.assertEqual(self.app.settings["_skin"], "moon")
        self.assertNotIn("light", self.app.settings)

    def test_a_time_keeps_the_skin(self):
        self.app.settings["_skin"] = "moon"
        out = self.skin("dawn")
        self.assertEqual(
            (self.app.theme.name, self.app.theme.light), ("moon", "dawn")
        )
        self.assertEqual(self.app.settings["light"], "dawn")
        self.assertIn("dawn", out)

    def test_both_at_once(self):
        self.skin("ledger dusk")
        self.assertEqual(
            (self.app.theme.name, self.app.theme.light), ("ledger", "dusk")
        )
        self.assertEqual(self.app.restyled, [("ledger", "dusk")])
        self.assertTrue(self.saved)

    def test_auto_goes_back_to_what_the_terminal_said(self):
        self.app.settings["light"] = "dusk"
        self.skin("auto")
        self.assertEqual(self.app.settings["light"], "auto")
        self.assertEqual(self.app.theme.light, "day")

    def test_the_receipt_is_one_line_naming_skin_and_time(self):
        out = self.skin("verdigris night").strip()
        self.assertEqual(len(out.splitlines()), 1)
        self.assertIn("verdigris", out)
        self.assertIn("night", out)

    def test_a_word_that_is_neither_changes_nothing_and_says_so(self):
        out = self.skin("foll")
        self.assertIn("foll", out)
        self.assertIn("fool", out)  # the near miss
        self.assertEqual(self.app.restyled, [])
        self.assertEqual(self.saved, [])


class TheGround(_Skin):
    def test_clear_and_paint(self):
        sc = mock.Mock()
        self.app.screen = sc
        self.skin("clear")
        self.assertEqual(self.app.settings["ground"], "clear")
        sc.set_ground.assert_called_with("clear")
        self.skin("paint")
        sc.set_ground.assert_called_with("paint")


class ThroughSet(_Skin):
    def set(self, arg):
        buf = io.StringIO()
        render._console = Console(file=buf, width=120, force_terminal=False)
        commands.get("set").handler(self.app, arg)

    def test_light(self):
        self.app.settings["_skin"] = "verdigris"
        self.set("light dawn")
        self.assertEqual(
            (self.app.theme.name, self.app.theme.light), ("verdigris", "dawn")
        )

    def test_ground(self):
        sc = mock.Mock()
        self.app.screen = sc
        self.set("ground clear")
        sc.set_ground.assert_called_with("clear")


class WithNoScreen(_Skin):
    """A child is `Session` with no terminal: it has no `restyle` and no
    banner, and `/set light` reaches the same door `/skin` uses."""

    def test_set_and_skin_change_the_theme_and_raise_nothing(self):
        bare = type("Child", (), {})()
        bare.theme = theme.get("fool")
        bare.settings = {}
        bare.t = bare.theme
        self.app = bare
        buf = io.StringIO()
        render._console = Console(file=buf, width=120, force_terminal=False)
        commands.get("set").handler(bare, "light dawn")
        self.assertEqual(bare.theme.light, "dawn")
        self.skin("moon")
        self.assertEqual(bare.theme.name, "moon")


class TheTerminalReadsMotionLive(unittest.TestCase):
    def test_the_screen_is_handed_the_live_table(self):
        from yvsai.app import Repl

        ns = type("R", (), {"settings": {"motion": "off"}})()
        self.assertEqual(Repl._setting(ns, "motion", "on"), "off")
        ns.settings = {}
        self.assertEqual(Repl._setting(ns, "motion", "on"), "on")

    def test_and_the_run_hands_it_over(self):
        import inspect

        from yvsai.app import Repl

        self.assertIn("setting=self._setting", inspect.getsource(Repl.run))


class Reload(_Skin):
    def test_reload_reads_the_folder_again_and_says_what_is_wrong(self):
        folder = Path(tempfile.mkdtemp())
        (folder / "mine.json").write_text(json.dumps({"base": "mist"}))
        (folder / "bad.json").write_text("{ nope")
        with mock.patch("yvsai.paths.themes_dir", return_value=folder):
            out = self.skin("reload")
        self.assertIn("mine", theme.user_names())
        self.assertIn("bad.json", out)
        self.skin("mine")
        self.assertEqual(self.app.theme.name, "mine")


class ThePicker(_Skin):
    def setUp(self):
        super().setUp()
        tr = Transcript()
        self.sc = Screen(
            theme.get("fool"), str(Path(tempfile.mkdtemp()) / "h"), tr
        )
        self.app.screen = self.sc
        # Enter sends the line a user would type, and the dispatcher
        # runs it: here, the handler itself.
        self.sc.on_submit = lambda line: self.skin(line.split(" ", 1)[1])

    def test_bare_opens_a_picker_on_the_current_theme(self):
        self.app.theme = theme.get("moon", "dusk")
        self.skin("")
        dlg = self.sc.dialog
        self.assertTrue(dlg.is_open)
        self.assertEqual(dlg.current().key, "moon")
        self.assertEqual(
            len(dlg.rows()), len({th.name for th in theme.all_themes()})
        )

    def test_moving_previews_and_escape_puts_it_back(self):
        was = self.app.theme
        self.skin("")
        self.sc.dialog.move(1)
        moved = self.app.theme
        self.assertNotEqual((moved.name, moved.light), (was.name, was.light))
        self.assertIs(self.sc.roles.real, moved)
        self.assertEqual(self.saved, [], "a preview is not a choice")
        self.sc.dialog.close()  # Escape, or a dialog in its place
        self.assertIs(self.app.theme, was)
        self.assertIs(self.sc.roles.real, was)

    def test_enter_keeps_it(self):
        """The list chooses a skin and keeps the time, as `/skin <name>` does;
        a time is chosen on the page behind →."""
        self.skin("")
        self.sc.dialog.move(2)
        chosen = self.app.theme
        self.sc.dialog.enter()
        self.assertFalse(self.sc.dialog.is_open)
        self.assertEqual(self.app.theme.name, chosen.name)
        self.assertIs(self.sc.roles.real, self.app.theme)
        self.assertEqual(self.app.settings["_skin"], chosen.name)
        self.assertNotIn("light", self.app.settings)
        self.assertTrue(self.saved)


class OnTheTerminalsGround(_Skin):
    """`/skin` and `/set` reach it the same way."""

    def setUp(self):
        super().setUp()
        self.app._bg_seen = "#300A24"
        self.traced = []
        p = mock.patch(
            "yvsai.core.trace.event",
            lambda kind, **f: self.traced.append((kind, f)),
        )
        p.start()
        self.addCleanup(p.stop)

    def test_a_skin_is_worn_on_the_terminals_background(self):
        self.skin("moon")
        th = self.app.theme
        self.assertEqual(th.name, "moon")
        self.assertTrue(th.terminal_ground)
        self.assertEqual(th.ground, "#300A24")
        self.assertEqual(th.light, "night")  # the colour's, not "day"

    def test_a_time_is_saved_and_the_terminal_still_decides(self):
        out = self.skin("dawn")
        self.assertEqual(self.app.settings["light"], "dawn")
        self.assertTrue(self.app.theme.terminal_ground)
        self.assertEqual(self.app.theme.light, "night")
        self.assertIn("terminal", out)
        self.assertIn("/skin paint", out)

    def test_paint_wears_the_skins_own_ground(self):
        sc = mock.Mock()
        self.app.screen = sc
        self.skin("paint")
        self.assertEqual(self.app.settings["ground"], "paint")
        sc.set_ground.assert_called_with("paint")
        self.assertFalse(self.app.theme.terminal_ground)
        self.assertEqual(self.app.theme.light, "day")  # light auto's

    def test_and_auto_puts_the_fit_back(self):
        self.skin("paint")
        self.skin("auto")  # the time of day, which is the terminal's
        self.assertFalse(self.app.theme.terminal_ground)
        buf = io.StringIO()
        render._console = Console(file=buf, width=120, force_terminal=False)
        commands.get("set").handler(self.app, "ground auto")
        self.assertTrue(self.app.theme.terminal_ground)

    def test_clear_wears_the_skins_own_colours_unpainted(self):
        self.skin("clear")
        self.assertEqual(self.app.settings["ground"], "clear")
        self.assertFalse(self.app.theme.terminal_ground)

    def test_nothing_reported_is_painted_and_traced_once(self):
        self.app._bg_seen = None
        self.skin("moon")
        self.skin("moon")
        self.assertFalse(self.app.theme.terminal_ground)
        self.assertEqual(self.app.theme.light, "day")
        rows = [f for k, f in self.traced if k == "look_painted"]
        self.assertEqual(len(rows), 1)
        self.assertIn("reported", rows[0]["why"])

    def test_a_colour_nothing_fits_is_painted_and_traced(self):
        self.app._bg_seen = "#808080"
        out = self.skin("moon")
        self.assertFalse(self.app.theme.terminal_ground)
        rows = [f for k, f in self.traced if k == "look_painted"]
        self.assertEqual(rows[0]["ground"], "#808080")
        self.assertIn("text", rows[0]["why"])
        # Nothing alarming on screen: the receipt alone.
        self.assertEqual(len(out.strip().splitlines()), 1)
        self.assertIn("moon", out)

    def test_a_theme_of_one_time_is_painted(self):
        theme.set_user(
            {
                "plain": theme.make(
                    "plain",
                    "",
                    theme._PAYLOADS["fool"]["glyphs"],
                    "night",
                    theme.roles_of("fool", "night"),
                )
            }
        )
        self.skin("plain")
        self.assertEqual(self.app.theme.name, "plain")
        self.assertFalse(self.app.theme.terminal_ground)

    def test_a_reload_refits_on_the_terminal(self):
        folder = Path(tempfile.mkdtemp())
        (folder / "slate.json").write_text(
            json.dumps({"base": "moon", "seeds": {"accent": "#7FB2FF"}})
        )
        self.app.theme = theme.get("fool")
        self.app.settings["_skin"] = "slate"
        with mock.patch("yvsai.paths.themes_dir", return_value=folder):
            self.skin("reload")
            self.skin("slate")
        self.assertEqual(self.app.theme.name, "slate")
        self.assertTrue(self.app.theme.terminal_ground)

    def test_the_door_at_boot_is_the_same(self):
        from yvsai.commands import system

        th = system.theme_for(self.app, "verdigris")
        self.assertTrue(th.terminal_ground)
        self.assertEqual(th.ground, "#300A24")

    def test_the_text_weight_and_ground_reach_the_door(self):
        from yvsai.commands import system

        self.app.settings["ground"] = "paint"
        self.assertFalse(system.theme_for(self.app, "fool").terminal_ground)


class ThePickerOnTheTerminal(_Skin):
    def setUp(self):
        super().setUp()
        tr = Transcript()
        self.sc = Screen(
            theme.get("fool"), str(Path(tempfile.mkdtemp()) / "h"), tr
        )
        self.app.screen = self.sc
        self.app._bg_seen = "#300A24"
        self.app.theme, _ = theme.on_terminal("fool", "#300A24")
        self.sc.on_submit = lambda line: self.skin(line.split(" ", 1)[1])

    def test_one_row_a_skin_since_the_terminal_names_the_time(self):
        self.skin("")
        dlg = self.sc.dialog
        self.assertEqual(len(dlg.rows()), len(theme.SKINS))
        self.assertEqual(dlg.current().key, "fool")
        self.assertTrue(all(r.page is None for r in dlg.rows()))

    def test_an_arrow_previews_the_skin_fitted_on_the_terminal(self):
        self.skin("")
        self.sc.dialog.move(1)
        moved = self.app.theme
        self.assertNotEqual(moved.name, "fool")
        self.assertTrue(moved.terminal_ground)
        self.assertEqual(moved.ground, "#300A24")

    def test_enter_keeps_the_skin_and_pins_no_time(self):
        self.skin("")
        self.sc.dialog.move(2)
        chosen = self.app.theme
        self.sc.dialog.enter()
        self.assertEqual(self.app.settings["_skin"], chosen.name)
        self.assertNotIn("light", self.app.settings)
        self.assertTrue(self.app.theme.terminal_ground)


if __name__ == "__main__":
    unittest.main()
