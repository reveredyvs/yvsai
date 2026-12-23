"""The composer is a slate, not a box."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

WIDTHS = (60, 80, 100, 120)


class TheRuleLandsExactly(unittest.TestCase):
    def test_at_every_width(self):
        from yvsai.ui import caps
        from yvsai.ui.render import visible_len

        for cols in WIDTHS:
            with self.subTest(cols=cols):
                r = caps.rule(
                    caps.CAPS[0],
                    "commands",
                    "━",
                    caps.CAPS[1],
                    cols,
                    extra="3 of 49",
                )
                self.assertEqual(visible_len(r), cols)

    def test_with_a_two_column_cap_substituted(self):
        # The whole reason the caps live in one constant. A terminal
        # that renders ◤ wide must not shear every rule by two columns.
        from yvsai.ui import caps
        from yvsai.ui.render import visible_len

        for cols in WIDTHS:
            with self.subTest(cols=cols):
                r = caps.rule("漢", "commands", "━", "漢", cols)
                self.assertEqual(visible_len(r), cols)

    def test_the_label_survives(self):
        from yvsai.ui import caps

        self.assertIn(
            "commands",
            caps.rule(caps.CAPS[0], "commands", "━", caps.CAPS[1], 80),
        )

    def test_the_right_hand_slot_survives(self):
        from yvsai.ui import caps

        self.assertIn(
            "3 of 49",
            caps.rule(
                caps.CAPS[0],
                "commands",
                "━",
                caps.CAPS[1],
                80,
                extra="3 of 49",
            ),
        )

    def test_a_narrow_terminal_still_lands_exactly(self):
        from yvsai.ui import caps
        from yvsai.ui.render import visible_len

        r = caps.rule(
            caps.CAPS[0], "a very long label indeed", "━", caps.CAPS[1], 24
        )
        self.assertEqual(visible_len(r), 24)

    def test_a_plain_rule_needs_no_label(self):
        from yvsai.ui import caps
        from yvsai.ui.render import visible_len

        for cols in WIDTHS:
            with self.subTest(cols=cols):
                r = caps.rule(caps.CAPS[2], "", "━", caps.CAPS[3], cols)
                self.assertEqual(visible_len(r), cols)


class TheAsciiFallback(unittest.TestCase):
    def test_it_swaps_the_whole_set(self):
        from yvsai.ui import caps

        self.addCleanup(caps.set_ascii, False)
        caps.set_ascii(True)
        for c in caps.CAPS:
            with self.subTest(cap=c):
                self.assertTrue(c.isascii(), repr(c))

    def test_the_rule_still_lands_in_ascii(self):
        from yvsai.ui import caps
        from yvsai.ui.render import visible_len

        self.addCleanup(caps.set_ascii, False)
        caps.set_ascii(True)
        for cols in WIDTHS:
            with self.subTest(cols=cols):
                r = caps.rule(
                    caps.CAPS[0], "commands", "-", caps.CAPS[1], cols
                )
                self.assertEqual(visible_len(r), cols)

    def test_the_default_is_the_chevrons(self):
        # The control. A fallback that is always on is not a fallback.
        from yvsai.ui import caps

        self.assertEqual(caps.CAPS[0], "◤")


if __name__ == "__main__":
    unittest.main()


class TheProbeDecidesOnce(unittest.TestCase):
    """The fallback has to be reachable without editing the source."""

    def setUp(self):
        from yvsai.ui import caps

        self.addCleanup(caps.set_ascii, False)

    def test_asking_for_it_gets_it(self):
        from yvsai.ui import caps

        self.assertTrue(caps.detect({"YVSAI_ASCII": ""}))

    def test_presence_not_value(self):
        # The form people actually type, and the form NO_COLOR
        # specifies.
        from yvsai.ui import caps

        self.assertTrue(caps.detect({"YVSAI_ASCII": ""}))
        self.assertTrue(caps.detect({"YVSAI_ASCII": "0"}))

    def test_a_dumb_terminal_gets_it(self):
        from yvsai.ui import caps

        self.assertTrue(caps.detect({"TERM": "dumb"}))

    def test_a_non_utf8_locale_gets_it(self):
        # It cannot encode ◤ at all, so the caps would arrive as
        # mojibake rather than as a shape somebody chose.
        from yvsai.ui import caps

        self.assertTrue(caps.detect({"LANG": "C"}))
        self.assertTrue(caps.detect({"LC_ALL": "en_US.ISO-8859-1"}))

    def test_a_normal_terminal_keeps_the_chevrons(self):
        # The control. A probe that always fires is not a probe.
        from yvsai.ui import caps

        self.assertFalse(
            caps.detect({"TERM": "xterm-256color", "LANG": "en_US.UTF-8"})
        )
        self.assertFalse(caps.detect({}))

    def test_probe_actually_swaps_the_set(self):
        from yvsai.ui import caps

        caps.probe({"YVSAI_ASCII": ""})
        self.assertTrue(all(c.isascii() for c in caps.CAPS))
        caps.probe({"LANG": "en_US.UTF-8"})
        self.assertEqual(caps.CAPS[0], "◤")


class TheClosingRuleColoursTheMode(unittest.TestCase):
    """The bottom rule peels the mode into its own fragment so it can be
    coloured where caps.rule() would bake the whole label into one muted
    string."""

    def rule(self, cols, prefix, mode):
        from yvsai.ui import caps
        from yvsai.ui.screen import Screen

        caps.probe({"LANG": "en_US.UTF-8"})
        stub = type("S", (), {})()
        stub.slate = lambda: prefix
        stub.slate_mode = lambda: mode
        # The layout, before `_closing_rule` lights its fill: the sheen
        # re-styles cells and never moves one.
        return Screen._closing_rule_frags.__get__(stub, type(stub))(cols)

    def test_it_lands_exactly_at_every_width(self):
        from yvsai.ui.render import visible_len

        for cols in (120, 100, 80, 60, 40, 24, 14, 10, 8):
            with self.subTest(cols=cols):
                frags = self.rule(
                    cols,
                    "DeepSeek-V4-Flash (high)",
                    ("Yolo", "class:mode.yolo"),
                )
                self.assertEqual(sum(visible_len(t) for _, t in frags), cols)

    def test_the_mode_is_its_own_styled_fragment(self):
        frags = self.rule(100, "Model (high)", ("Yolo", "class:mode.yolo"))
        styled = [(s, t) for s, t in frags if "mode." in s]
        self.assertEqual(len(styled), 1)
        self.assertEqual(styled[0][1], "Yolo")

    def test_a_narrow_rule_keeps_the_mode_over_the_model(self):
        # When only one can fit, the live token wins
        flat = "".join(
            t
            for _, t in self.rule(
                20,
                "A-Very-Long-Model-Name (max)",
                ("Manual", "class:mode.manual"),
            )
        )
        self.assertIn("Manual", flat)

    def test_a_too_narrow_rule_drops_to_bare_chrome(self):
        from yvsai.ui.render import visible_len

        frags = self.rule(8, "Model", ("Manual", "class:mode.manual"))
        self.assertEqual(sum(visible_len(t) for _, t in frags), 8)
        self.assertNotIn("Manual", "".join(t for _, t in frags))
