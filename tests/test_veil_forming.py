"""Compaction draws the veil arriving, with the word beside the eye."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.core import compaction as comp  # noqa: E402
from yvsai.ui import render  # noqa: E402

WIDTHS = (120, 100, 80, 78, 60, 44, 30, 24, 20, 12)
# (call, calls, prompt done, tokens, expect, now, clock)
FRAMES = (
    (1, 1, 0, 0, None, 4.0, "4s"),
    (1, 1, 0, 0, 20.0, 6.0, "6s"),
    (1, 1, 4_000, 0, None, 30.0, "30s"),
    (1, 1, 8_000, 140, None, 40.0, "40s"),
    (2, 3, 0, 0, None, 72.0, "1m 12s"),
    (3, 3, 8_000, 1_150, None, 198.0, "3m 18s"),
)


def _state(call, calls, prompt, tokens, expect):
    render.compacting_begin(
        turns=47, before=90_000, budget=comp.SUMMARY_BUDGET
    )
    render.compacting_call_begin(call, calls, now=0.0, expect_ttft=expect)
    if prompt:
        render.compacting_prompt(prompt, 8_000)
    if tokens:
        render.compacting_token(tokens)


def row(cols: int, frame=FRAMES[3], tick: int = 0) -> str:
    """The real method, through a Screen that only knows its width."""
    from yvsai.ui import theme
    from yvsai.ui.screen import Screen

    call, calls, prompt, tokens, expect, now, clock = frame
    _state(call, calls, prompt, tokens, expect)
    try:
        s = Screen.__new__(Screen)
        s.theme = theme.get(theme.DEFAULT)
        s._spin_i = tick
        s.width = lambda: cols
        frags = s._veil_forming(
            render.compacting(), "◉", "c", clock, cols, now=now
        )
        return "".join(f[1] for f in frags)
    finally:
        render.compacting_end()


class ItNeverWraps(unittest.TestCase):
    """Anything drawn into a fixed window crops, never wraps."""

    def test_every_frame_lands_exactly_at_every_width(self):
        from yvsai.ui.render import visible_len

        for cols in WIDTHS:
            for frame in FRAMES:
                with self.subTest(cols=cols, frame=frame):
                    self.assertEqual(visible_len(row(cols, frame)), cols)

    def test_the_word_survives_the_narrowest_terminal(self):
        # The rule sheds from its least informative end and
        # "compacting" is the last thing standing, because a bare
        # elapsed time does not say what is elapsing.
        for cols in (30, 24, 20):
            with self.subTest(cols=cols):
                self.assertIn("compacting", row(cols))


class TheWordIsBesideTheEye(unittest.TestCase):
    def test_eye_then_word_at_the_head(self):
        r = row(80)
        self.assertIn("◉ compacting", r)
        # Where the running-tool rule puts its eye: inset from the cap,
        # not at the far right after the fog.
        self.assertLess(r.index("◉"), 8)

    def test_the_fog_follows_the_word(self):
        r = row(80)
        self.assertLess(r.index("compacting"), r.index("▓"))


class TheStageIsSaidWhenThereIsMoreThanOne(unittest.TestCase):
    def test_one_call_says_nothing_about_parts(self):
        self.assertNotIn("part", row(80, FRAMES[3]))

    def test_two_of_three(self):
        self.assertIn("part 2 of 3", row(80, FRAMES[4]))

    def test_the_stage_goes_before_the_word_does(self):
        r = row(44, FRAMES[4])
        self.assertIn("compacting", r)
        self.assertNotIn("part", r)


class ThePercentIsTheMeasuredShare(unittest.TestCase):
    def test_prompt_read_and_tokens_in(self):
        # Prompt read (half) plus 140 of 1,200 tokens (a twelfth of the
        # other half): 56%.
        self.assertIn("56%", row(80, FRAMES[3]))

    def test_a_third_in_at_the_second_of_three(self):
        self.assertIn("33%", row(80, FRAMES[4]))

    def test_it_never_says_a_hundred(self):
        r = row(80, (1, 1, 8_000, 10_000, None, 99.0, "1m 39s"))
        self.assertNotIn("100%", r)
        self.assertIn("98%", r)


class TheHostedWaitIsHatched(unittest.TestCase):
    def test_before_the_first_token_the_head_is_an_estimate(self):
        r = row(80, FRAMES[1])
        self.assertIn("▒", r)
        self.assertNotIn("▓", r)

    def test_a_reported_prompt_is_solid(self):
        self.assertIn("▓", row(80, FRAMES[2]))

    def test_with_nothing_known_the_head_pulses(self):
        heads = {
            row(80, FRAMES[0], tick=i).split("compacting ━ ")[1][0]
            for i in range(3)
        }
        self.assertEqual(len(heads), 3, heads)


class TheRightHandSide(unittest.TestCase):
    def test_clock_and_esc_at_eighty(self):
        r = row(80)
        self.assertIn(" 40s ", r)
        self.assertTrue(r.rstrip().endswith("Esc ━◥"), r)


class OneBudget(unittest.TestCase):
    """The denominator the screen divides by is the summary's budget, the
    number the request gives the summary."""

    def test_the_request_reads_the_constant(self):
        import inspect

        from yvsai import app

        src = inspect.getsource(app.Repl.do_compact)
        self.assertIn("budget = comp.summary_tokens(ctx)", src)
        self.assertIn("cap = budget", src)
        self.assertIn("side_call(self.settings, cap,", src)

    def test_the_rule_is_told_the_same_one(self):
        import inspect

        from yvsai import app

        src = inspect.getsource(app.Repl.do_compact)
        self.assertIn("budget=budget", src)

    def test_it_is_cleared_when_the_work_ends(self):
        import inspect

        from yvsai import app

        src = inspect.getsource(app.Repl.do_compact)
        self.assertIn("finally:", src)
        self.assertIn("R.compacting_end()", src)

    def test_nothing_is_drawn_when_no_compaction_is_running(self):
        render.compacting_end()
        self.assertIsNone(render.compacting())


if __name__ == "__main__":
    unittest.main()
