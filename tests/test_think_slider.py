"""Bare `/think` is an effort slider, drawn and driven on a real Screen."""

from __future__ import annotations

import unittest

from tests.test_command_dialogs import _On, run
from tests.test_dialog import press
from yvsai.ui import caps, keymap
from yvsai.ui import dialog as D
from yvsai.ui import slider
from yvsai.ui.render import visible_len

LEVELS = ["none", "minimal", "low", "medium", "high", "xhigh", "max"]


class TheLayout(unittest.TestCase):
    """`slider.lay` is pure: labels, the highlighted one and a width in, the
    rule and the levels row out, each exactly that many cells."""

    def check(self, labels, sel, width):
        rule, names, shown = slider.lay(labels, sel, width)
        rule_text = "".join(t for _c, t in rule)
        names_text = "".join(t for _c, t in names)
        self.assertEqual(visible_len(rule_text), width, rule_text)
        self.assertEqual(visible_len(names_text), width, names_text)
        self.assertEqual(rule_text.count("▲"), 1)
        # The ▲ stands over the highlighted label, within its cells.
        at = rule_text.index("▲")
        word = shown[sel]
        start = names_text.index(word, max(0, at - len(word)))
        self.assertLessEqual(start, at)
        self.assertLess(at, start + len(word))
        # Every label is there, in order, none touching the next.
        pos = -2
        for w in shown:
            i = names_text.index(w, pos + 2)
            self.assertGreater(i, pos + 1)
            pos = i + len(w) - 1
        return rule_text, names_text, shown

    def test_wide_keeps_every_word_and_both_ends(self):
        for sel in range(len(LEVELS)):
            rule, _names, shown = self.check(LEVELS, sel, 76)
            self.assertTrue(rule.startswith("Faster "))
            self.assertTrue(rule.endswith(" Smarter"))
            self.assertEqual(shown, LEVELS)

    def test_sixty_columns_shortens_the_words_and_keeps_the_ends(self):
        rule, _n, shown = self.check(LEVELS, 3, 56)
        self.assertTrue(rule.startswith("Faster "))
        self.assertIn("med", shown)
        self.assertNotIn("medium", shown)

    def test_five_levels_fit_whole_at_sixty(self):
        five = ["low", "medium", "high", "xhigh", "max"]
        _r, _n, shown = self.check(five, 4, 56)
        self.assertEqual(shown, five)

    def test_narrower_drops_the_ends_then_draws_the_level_alone(self):
        rule, _n, _s = self.check(LEVELS, 6, 36)
        self.assertNotIn("Faster", rule)
        rule, names, shown = slider.lay(LEVELS, 2, 20)
        text = "".join(t for _c, t in names)
        self.assertEqual(visible_len(text), 20)
        self.assertIn("low", text)
        self.assertNotIn("max", text)

    def test_the_highlight_is_its_heat_in_bold_and_the_rest_its_heat(self):
        # The colours per level are `test_slider_heat`'s; here, that
        # the highlighted level and its ▲ wear one bold tone and the
        # rest not.
        rule, names, _s = slider.lay(LEVELS, 4, 76)
        picked = [c for c, t in names if t.strip() == "high"]
        self.assertEqual(picked, [slider.tone("warn", True)])
        others = [c for c, t in names if t.strip() == "low"]
        self.assertEqual(others, [slider.tone("accent")])
        self.assertIn((slider.tone("warn", True), "▲"), rule)

    def test_every_glyph_has_an_ascii_form(self):
        was = caps.ASCII_ON
        self.addCleanup(caps.set_ascii, was)
        caps.set_ascii(True)
        rule, names, _s = slider.lay(LEVELS, 3, 76)
        for frags in (rule, names):
            text = caps.asciify("".join(t for _c, t in frags))
            self.assertTrue(text.isascii(), text)
        for keys in slider.KEYS:
            self.assertTrue(caps.asciify(keys).isascii(), keys)


class _Slider(_On):
    def open(self, **settings):
        app = self.app(_reasoning_caps=lambda: None)
        app.settings.update(settings)
        run("think", app)
        return app

    def text(self) -> str:
        return "\n".join(self.grid())


class ThePanel(_Slider):
    COLS, ROWS = 80, 30

    def test_it_is_titled_effort_and_draws_the_rule(self):
        self.open(think="medium")
        self.assertTrue(self.sc.dialog.spec.slider)
        text = self.text()
        self.assertIn("┌╴Effort╶", text)
        rule = self.row_with(self.grid(), "Faster")
        self.assertIn("Smarter", rule)
        self.assertIn("▲", rule)
        names = self.row_with(self.grid(), "minimal")
        for level in LEVELS:
            self.assertIn(level, names)
        # The ▲ stands over medium, the level in force.
        at = rule.index("▲")
        i = names.index("medium")
        self.assertTrue(i <= at < i + len("medium"), (rule, names))

    def test_the_footer_says_what_enter_does_here(self):
        self.open()
        text = self.text()
        self.assertIn("←/→ to adjust", text)
        self.assertIn("Enter to use and save", text)
        self.assertIn("Esc to cancel", text)

    def test_the_sentence_is_the_highlighted_levels(self):
        self.open(think="medium")
        self.assertIn(slider.SAID["medium"][:30], self.text())
        press(self.sc, "right", "right", "right")
        self.assertIn(slider.SAID["max"][:30], self.text())

    def test_every_row_fits_in_cells(self):
        self.open()
        for r in self.grid():
            self.assertLessEqual(visible_len(r.rstrip()), self.cols)

    def test_arrows_move_the_mark_and_send_nothing(self):
        self.open(think="medium")
        before = self.row_with(self.grid(), "Faster").index("▲")
        press(self.sc, "right")
        self.grid()  # the key's frame starts the glide; read where it lands
        now = self.sc._now()
        self.sc._now = lambda: now + 1.0
        after = self.row_with(self.grid(), "Faster").index("▲")
        self.assertGreater(after, before)
        self.assertEqual(self.sc.dialog.current().key, "high")
        self.assertEqual(self.sent, [])
        self.assertIn("now medium", self.text())

    def test_up_down_and_letters_do_nothing(self):
        # Tab is the Ultrawork column's.
        self.open(think="medium")
        press(self.sc, "up", "down", "space", "high", "?")
        self.assertEqual(self.sc.dialog.current().key, "medium")
        self.assertEqual(self.sc.dialog.filter.text, "")
        self.assertFalse(self.sc._help)
        self.assertEqual(self.sent, [])
        self.assertTrue(self.sc.dialog.is_open)

    def test_enter_applies_through_the_typed_door_and_closes(self):
        self.open(think="medium")
        press(self.sc, "right", "enter")
        self.assertEqual(self.sent, ["/think high"])
        self.assertFalse(self.sc.dialog.is_open)

    def test_enter_on_the_level_in_force_closes_and_sends_nothing(self):
        self.open(think="medium")
        press(self.sc, "enter")
        self.assertEqual(self.sent, [])
        self.assertFalse(self.sc.dialog.is_open)

    def test_esc_cancels(self):
        self.open(think="medium")
        press(self.sc, "right", "right", "escape")
        self.assertEqual(self.sent, [])
        self.assertFalse(self.sc.dialog.is_open)
        self.assertIs(
            self.sc.app.layout.current_control, self.sc.input.control
        )

    def test_the_status_line_names_the_sliders_keys(self):
        self.open()
        self.assertIs(self.sc.context(), keymap.Ctx.DIALOG)
        words = self.sc._footer_words(keymap.footer(keymap.Ctx.DIALOG))
        said = {b.key: b.what for b in words}
        self.assertEqual(said.get("←→"), "adjust")
        self.assertEqual(said.get("esc"), "cancel")
        self.assertNotIn("tab s-tab", said)
        self.assertNotIn("↑↓ ←→", said)

    def test_the_selected_level_is_drawn_bold_in_its_heat(self):
        # With motion off the word rests from the first frame.
        self.sc.setting = lambda name, default: (
            "off" if name == "motion" else default
        )
        self.open(think="low")
        frags = self.sc.dialog._body()
        pick = slider.tone("accent", True)
        picked = [t.strip() for c, t in frags if c == pick]
        self.assertIn("▲", picked)
        self.assertIn("low", picked)
        style = self.sc._styles()["heat.accent.pick"]
        self.assertIn("bold", style)
        self.assertIn(self.sc.theme.accent, style)

    def test_a_card_collapses_it_to_one_row(self):
        self.open(think="medium")
        self.sc._ask = [object()]
        self.addCleanup(setattr, self.sc, "_ask", None)
        self.assertTrue(self.sc.dialog.collapsed())
        self.assertIn("Effort", self.sc.dialog._lead_text())


class AtSixtyColumns(_Slider):
    COLS, ROWS = 60, 24

    def test_it_fits_and_shortens_the_words(self):
        self.open(think="xhigh")
        grid = self.grid()
        for r in grid:
            self.assertLessEqual(visible_len(r.rstrip()), self.cols)
        rule = self.row_with(grid, "Faster")
        self.assertIn("▲", rule)
        names = self.row_with(grid, "med")
        at = rule.index("▲")
        i = names.index("xhi")
        self.assertTrue(i <= at < i + 3, (rule, names))
        self.assertIn("Enter", self.text())
        self.assertNotIn("window too small", self.text().lower())


class WhatTheModelHas(_Slider):
    def fit(self, kind, have=()):
        from unittest import mock

        return mock.patch(
            "yvsai.commands.config._think_fit", lambda app: (kind, list(have))
        )

    def test_a_model_that_only_toggles_offers_off_and_on(self):
        with self.fit("toggle"):
            self.open(think="high")
        grid = self.grid()
        names = self.row_with(grid, "off")
        self.assertIn("on", names.replace("off", ""))
        self.assertNotIn("medium", names)
        self.assertIn(slider.SAID_ON[:25], self.text())

    def test_a_models_own_levels(self):
        with self.fit("levels", ["low", "high", "max"]):
            self.open(think="high")
        names = self.row_with(self.grid(), "low")
        for level in ("none", "low", "high", "max"):
            self.assertIn(level, names)
        self.assertNotIn("medium", names)

    def test_where_thinking_does_not_apply_it_says_so(self):
        with self.fit("none"):
            self.open(think="none")
        text = self.text()
        self.assertIn("does not apply", text)
        self.assertNotIn("▲", text)
        self.assertNotIn("Faster", text)
        self.assertIn("Esc to close", text)
        press(self.sc, "right", "enter")
        self.assertEqual(self.sent, [])


class TypedFormsStay(_Slider):
    def test_a_typed_level_opens_nothing(self):
        from yvsai import commands

        self.assertFalse(commands.opens_dialog("/think high"))

    def test_the_spec_is_a_slider_and_its_rows_close(self):
        self.open()
        spec = self.sc.dialog.spec
        self.assertTrue(spec.slider)
        rows = [r for _n, rs in spec.tabs for r in rs]
        self.assertTrue(all(r.kind == D.PICK and r.closes for r in rows))


if __name__ == "__main__":
    unittest.main()
