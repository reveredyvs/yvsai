"""Text may be drawn heavy, for thin text on a dark ground."""

from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_role_colours_screen import _OnScreen  # noqa: E402

from yvsai.core import params  # noqa: E402
from yvsai.ui import render, theme  # noqa: E402


def _param(name):
    return params.ALL[name]


class TheSetting(unittest.TestCase):
    def test_regular_by_default_and_heavy_on_request(self):
        p = _param("text_weight")
        self.assertEqual(p.default, "regular")
        self.assertEqual(tuple(p.choices), ("heavy", "regular"))

    def test_it_is_put_in_force_by_the_look_door(self):
        from yvsai.commands import config

        src = Path(config.__file__).read_text()
        self.assertRegex(src, r'name in \([^)]*"text_weight"')


class TheRoot(_OnScreen):
    def weight(self, value):
        self.sc.setting = lambda name, default: (
            value if name == "text_weight" else default
        )
        self.sc.set_ground(self.sc._ground)

    def test_heavy_makes_the_root_bold(self):
        self.weight("heavy")
        with mock.patch.dict(os.environ, {"COLORTERM": "truecolor"}):
            self.assertTrue(self.resolve("class:ground").bold)

    def test_regular_is_the_default_when_nothing_is_set(self):
        self.sc.setting = lambda name, default: default
        self.sc.set_ground(self.sc._ground)
        self.assertFalse(self.resolve("class:ground").bold)

    def test_heavy_holds_on_a_clear_ground_too(self):
        # Weight is not the ground's: a terminal with its own blur
        # wants the heavy text as much as a painted one.
        self.weight("heavy")
        self.sc.set_ground("clear")
        self.assertTrue(self.resolve("class:ground").bold)

    def test_regular_is_not_bold(self):
        self.weight("regular")
        with mock.patch.dict(os.environ, {"COLORTERM": "truecolor"}):
            self.assertFalse(self.resolve("class:ground").bold)
            self.assertEqual(
                self.resolve("class:ground").color.lower(),
                self.real.text.lstrip("#").lower(),
            )

    def test_a_line_with_no_weight_of_its_own_inherits_it(self):
        # What the transcript writes is ANSI with resets; a reset asks
        # for nothing, so the root's bold is what the cell is drawn in.
        self.weight("heavy")
        self.assertTrue(self.resolve("class:ground ").bold)


class TheShellPane(unittest.TestCase):
    def test_the_person_s_shell_keeps_its_own_weight(self):
        from yvsai.ui import shellpane

        src = Path(shellpane.__file__).read_text()
        self.assertIn('style="class:ground nobold"', src)


class StrongStillStandsOut(unittest.TestCase):
    """Under heavy every cell is bold, so strong takes a colour too."""

    def setUp(self):
        was = render.HEAVY
        self.addCleanup(render.set_heavy, was)
        render.set_heavy(True)

    def test_strong_takes_the_brightest_text_colour(self):
        t = theme.get("fool", "dusk")
        drawn = render.inline_md("a **b** c", t)
        self.assertIn(render._ansi(t.user) + render.BOLD + "b", drawn)

    def test_the_underscore_form_too(self):
        t = theme.get("fool", "dusk")
        self.assertIn(
            render._ansi(t.user) + render.BOLD + "b",
            render.inline_md("a __b__ c", t),
        )


class StrongIsBoldWhereTheRootIsNot(unittest.TestCase):
    def setUp(self):
        was = render.HEAVY
        self.addCleanup(render.set_heavy, was)
        render.set_heavy(False)

    def test_regular_draws_strong_as_plain_bold(self):
        t = theme.get("fool", "dusk")
        drawn = render.inline_md("a **b** c", t)
        self.assertIn("a " + render.BOLD + "b" + render.RESET, drawn)
        self.assertNotIn(render._ansi(t.user), drawn)

    def test_the_underscore_form_too(self):
        t = theme.get("fool", "dusk")
        drawn = render.inline_md("a __b__ c", t)
        self.assertIn("a " + render.BOLD + "b", drawn)
        self.assertNotIn(render._ansi(t.user), drawn)

    def test_with_no_screen_the_root_is_regular(self):
        # A child and `-p` draw no root at all, so nothing is bold that
        # strong would have to stand out from.
        import re

        src = Path(render.__file__).read_text()
        self.assertRegex(src, re.compile(r"^HEAVY = False$", re.M))


class TheLookDoorTellsTheWriter(unittest.TestCase):
    """The flag follows the setting: at boot and through `/set`."""

    def test_the_door_sets_it_from_the_setting(self):
        from types import SimpleNamespace

        from yvsai.commands import system

        was = render.HEAVY
        self.addCleanup(render.set_heavy, was)
        for value, want in (("heavy", True), ("regular", False)):
            with self.subTest(value=value):
                app = SimpleNamespace(
                    settings={"text_weight": value, "_skin": "fool"},
                    theme=theme.get("fool"),
                    screen=None,
                )
                system.apply_look(app)
                self.assertIs(render.HEAVY, want)

    def test_boot_sets_it_before_the_screen(self):
        from yvsai import app

        src = Path(app.__file__).read_text()
        i = src.index("def run(self)")
        j = src.index("screen_mod.Screen(", i)
        self.assertIn("render.set_heavy(", src[i:j])

    def test_body_text_is_untouched(self):
        t = theme.get("fool", "dusk")
        self.assertEqual(render.inline_md("a plain line", t), "a plain line")


if __name__ == "__main__":
    unittest.main()
