"""The opening rule: Ready when idle, the live readout when busy."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.ui import caps, theme  # noqa: E402
from yvsai.ui.render import visible_len  # noqa: E402
from yvsai.ui.screen import Screen, Transcript  # noqa: E402


class TheOpeningRule(unittest.TestCase):
    def setUp(self):
        from prompt_toolkit.application import create_app_session
        from prompt_toolkit.input import create_pipe_input
        from prompt_toolkit.output import DummyOutput

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        pipe = self.enterContext(create_pipe_input())
        self.enterContext(create_app_session(input=pipe, output=DummyOutput()))
        self.s = Screen(
            theme.get(theme.DEFAULT), str(Path(tmp.name) / "h"), Transcript()
        )
        caps.probe({"LANG": "en_US.UTF-8"})

    def flat(self, cols):
        self.s.width = lambda: cols
        return "".join(t for _, t in self.s._opening_rule(cols))

    def width_of(self, cols):
        self.s.width = lambda: cols
        return sum(visible_len(t) for _, t in self.s._opening_rule(cols))

    # -- idle --------------------------------------------------------------

    def test_idle_says_ready_not_ask(self):
        self.s._spin_elapsed = 0.0
        rule = self.flat(80)
        self.assertIn("Ready", rule)
        self.assertNotIn("ask", rule.lower())

    def test_idle_lands_exactly(self):
        self.s._spin_elapsed = 0.0
        for cols in (100, 80, 60, 40, 20, 8):
            with self.subTest(cols=cols):
                self.assertEqual(self.width_of(cols), cols)

    # -- busy --------------------------------------------------------------

    def busy(self):
        # Past the 200ms delay, mid-stream, tokens coming back.
        self.s.tick(elapsed=0.05, tokens=0, word="Percolating")
        self.s.tick(elapsed=8.0, tokens=641, word="Percolating")
        self.s._spin_dir = "down"

    def test_busy_folds_the_readout_in(self):
        self.busy()
        rule = self.flat(80)
        self.assertIn("Percolating", rule)
        self.assertIn("8s", rule)
        self.assertIn("641", rule)
        self.assertIn("Esc", rule)
        self.assertNotIn("Ready", rule)

    def test_busy_carries_the_eye(self):
        self.busy()
        rule = self.flat(80)
        self.assertIn(theme.get(theme.DEFAULT).eye, rule)

    def test_the_arrow_leads_its_token_count(self):
        self.busy()
        rule = self.flat(80)
        self.assertRegex(rule, r"↓ 641")

    def test_the_word_comes_before_the_arrow(self):
        # Reading order is eye, word, then the `· ↓ 641` group.
        self.busy()
        rule = self.flat(80)
        self.assertLess(rule.index("Percolating"), rule.index("↓"))

    def test_the_fill_runs_between_the_clock_and_esc(self):
        # The stretch fill ends the left readout; the clock, a single
        # ━, and Esc are pinned to the right cap.
        self.busy()
        rule = self.flat(80)
        self.assertRegex(rule, r"\d+s ━ Esc")

    def test_the_arrow_reflects_direction_not_token_count(self):
        self.s.tick(elapsed=0.05, tokens=0, word="Working")
        self.s.tick(elapsed=2.0, tokens=0, word="Working", direction="up")
        self.assertIn("↑", self.flat(80))
        self.s.tick(elapsed=9.0, tokens=200, word="Working", direction="down")
        self.assertIn("↓", self.flat(80))

    def test_the_eye_holds_still_as_the_word_rotates(self):
        # The eye owns a fixed place: the rotating word must not slide
        # it.
        self.busy()
        heads = set()
        for w in ("Bash", "Percolating", "Divining"):
            self.s.tick(elapsed=18.0, tokens=641, word=w)
            self.s._spin_dir = "down"
            rule = self.flat(80)
            eye = theme.get(theme.DEFAULT).eye
            heads.add(rule[: rule.index(eye) + 2])
        self.assertEqual(len(heads), 1, f"the eye's position moved: {heads}")

    def test_busy_lands_exactly_at_every_width(self):
        self.busy()
        for cols in (120, 100, 80, 60, 44, 30, 20, 12, 8):
            with self.subTest(cols=cols):
                self.assertEqual(self.width_of(cols), cols)

    def test_esc_is_the_last_thing_to_go(self):
        self.busy()
        rule = self.flat(30)
        self.assertIn("Esc", rule)

    def test_a_fast_turn_keeps_the_rule_on_ready(self):
        # Below the spinner delay the readout must not show
        self.s.tick(elapsed=0.05, tokens=0, word="Percolating")
        self.assertIn("Ready", self.flat(80))


class TheLastSlotBeforeTheCap(unittest.TestCase):
    def setUp(self):
        from prompt_toolkit.application import create_app_session
        from prompt_toolkit.input import create_pipe_input
        from prompt_toolkit.output import DummyOutput

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        pipe = self.enterContext(create_pipe_input())
        self.enterContext(create_app_session(input=pipe, output=DummyOutput()))
        self.s = Screen(
            theme.get(theme.DEFAULT), str(Path(tmp.name) / "h"), Transcript()
        )
        caps.probe({"LANG": "en_US.UTF-8"})
        self.s.tick(elapsed=0.05, tokens=0, word="Bash")
        self.s.tick(elapsed=18.0, tokens=641, word="Bash")
        self.s._spin_dir = "down"

    def flat(self, cols):
        self.s.width = lambda: cols
        return "".join(t for _, t in self.s._opening_rule(cols))

    def width_of(self, cols):
        self.s.width = lambda: cols
        return sum(visible_len(t) for _, t in self.s._opening_rule(cols))

    def test_a_priced_session_shows_what_it_has_spent(self):
        self.s.slate_cost = lambda: "$0.043"
        rule = self.flat(80)
        self.assertIn("$0.043", rule)
        self.assertNotIn("Esc", rule)

    def test_an_unpriced_session_keeps_esc(self):
        self.s.slate_cost = lambda: ""
        self.assertIn("Esc", self.flat(80))

    def test_no_price_never_renders_as_zero(self):
        # Free and unpriced are different facts. $0.00 answers a
        # question nobody could ask.
        self.s.slate_cost = lambda: ""
        self.assertNotIn("$", self.flat(80))

    def test_the_spend_is_the_last_thing_to_go(self):
        self.s.slate_cost = lambda: "$0.043"
        self.assertIn("$0.043", self.flat(30))

    def test_it_lands_exactly_at_every_width(self):
        # A wider token in a fixed row is how a rule comes to wrap, and
        # the spend is up to three cells wider than the word it
        # replaced.
        for spend in (
            "",
            "$0.043",
            "~$0.043",
            "$1240",
            "(~$0.043)",
            # A session that switched tiers carries both, which is
            # the widest this slot ever gets.
            "~$0.010 · (~$0.300)",
        ):
            self.s.slate_cost = lambda spend=spend: spend
            for cols in (120, 100, 80, 60, 44, 30, 20, 12, 8):
                with self.subTest(spend=spend, cols=cols):
                    self.assertEqual(self.width_of(cols), cols)

    def test_the_idle_rule_carries_it_too(self):
        # The busy rule shows it, but while a turn runs you are
        # watching the word. Idle is when anyone actually reads the
        # number.
        self.s._spin_elapsed = 0.0
        self.s.slate_cost = lambda: "$0.043"
        rule = self.flat(80)
        self.assertIn("Ready", rule)
        self.assertIn("$0.043", rule)

    def test_the_idle_rule_lands_exactly_with_it(self):
        self.s._spin_elapsed = 0.0
        self.s.slate_cost = lambda: "~$12.40"
        for cols in (100, 80, 60, 40, 20, 8):
            with self.subTest(cols=cols):
                self.assertEqual(self.width_of(cols), cols)


class TheEyeIsSingleWidthAndSteady(unittest.TestCase):
    """The eye must be one cell or it shears the rule it lives on, and it must
    be a single glyph."""

    def test_the_eye_is_one_cell_in_every_skin(self):
        for name in theme.names():
            with self.subTest(skin=name):
                self.assertEqual(visible_len(theme.get(name).eye), 1)

    def test_the_eye_is_steady_not_a_cycle(self):
        # One glyph, so there is nothing to advance and nothing to
        # flash.
        self.assertEqual(len(theme.get(theme.DEFAULT).eye), 1)

    def test_the_visible_indicator_is_not_the_generic_braille_cycle(self):
        # The taste rule: derive from the subject, do not ship the
        # shape every other CLI ships. Braille dots is that shape.
        self.assertNotIn("⠋", theme.get(theme.DEFAULT).eye)


if __name__ == "__main__":
    unittest.main()
