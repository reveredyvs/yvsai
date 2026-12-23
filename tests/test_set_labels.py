"""`/set` in words: every setting named as a user would say it."""

from __future__ import annotations

import unittest
from types import SimpleNamespace as NS

from yvsai import commands
from yvsai.commands import config as C
from yvsai.core import params
from yvsai.core.params import ALL, label_of
from yvsai.ui.render import visible_len

from tests.dialog_rig import Rig, press


class TheLabels(unittest.TestCase):
    def test_every_parameter_has_a_label_in_words(self):
        for p in ALL.values():
            with self.subTest(p.name):
                self.assertTrue(p.label)
                self.assertNotIn("_", p.label)
                self.assertTrue(p.label[0].isupper(), p.label)
                self.assertLessEqual(visible_len(p.label), 28, p.label)

    def test_derivation(self):
        self.assertEqual(label_of("sandbox_read"), "Sandbox read")
        self.assertEqual(label_of("permission_mode"), "Permission mode")
        self.assertEqual(label_of("ctx"), "Context size")
        self.assertEqual(label_of("top_p"), "Top P")
        self.assertEqual(label_of("max_tokens"), "Reply cap (tokens)")

    def test_known_short_forms_stay_upper_case(self):
        self.assertEqual(label_of("subscription_url"), "Subscription URL")
        self.assertEqual(label_of("xtc_threshold"), "XTC threshold")
        self.assertEqual(label_of("dry_base"), "DRY base")

    def test_no_two_settings_read_the_same(self):
        seen: dict[str, str] = {}
        for p in ALL.values():
            self.assertNotIn(p.label, seen, (p.name, seen.get(p.label)))
            seen[p.label] = p.name

    def test_an_override_names_a_real_setting(self):
        self.assertLessEqual(set(params._LABELS), set(ALL))


class TheLines(unittest.TestCase):
    def test_lines_are_unchanged(self):
        app = NS(settings={})
        for p in ALL.values():
            row = C._param_row(app, p)
            with self.subTest(p.name):
                self.assertEqual(row.key, p.name)
                self.assertEqual(row.label, p.label)
                self.assertEqual(
                    row.line(p.default), C.set_line(p.name, p.default)
                )


class OnTheScreen(Rig):
    COLS, ROWS = 120, 34

    def setUp(self):
        super().setUp()
        from yvsai.ui import theme

        self.app = NS(
            settings=dict(params.defaults()),
            t=theme.get("fool", "night"),
            screen=self.sc,
        )

    def set(self, arg: str = "") -> None:
        commands.get("set").handler(self.app, arg)

    def test_rows_say_what_they_are(self):
        self.set()
        text = "\n".join(self.grid())
        self.assertIn("Permission mode", text)
        self.assertNotIn("permission_mode", text)

    def test_search_still_finds_the_key(self):
        self.set()
        press(self.sc, "sandbox_re")
        self.assertEqual(self.sc.dialog.current().label, "Sandbox read")

    def test_the_title_and_the_count(self):
        self.set()
        top = self.grid()
        self.row_with(top, "Settings")
        self.row_with(top, f"{len(ALL)} settings")
        press(self.sc, "zzzz")
        self.row_with(self.grid(), 'No settings match "zzzz"')


if __name__ == "__main__":
    unittest.main()
