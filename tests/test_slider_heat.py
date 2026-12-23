"""The effort slider's colour and motion: a heat ramp, a glide, a shimmer."""

from __future__ import annotations

import unittest
from unittest import mock

from tests.test_dialog import press
from tests.test_think_slider import LEVELS, _Slider
from yvsai.ui import colourmath as cm
from yvsai.ui import colours, slider, theme
from yvsai.ui.render import visible_len


def _depth(depth):
    return mock.patch.object(colours, "detect", return_value=depth)


class TheRamp(unittest.TestCase):
    def test_seven_levels(self):
        self.assertEqual(
            slider.heat(7),
            ["muted", "accent", "accent", "accent", "warn", "warn", "error"],
        )

    def test_a_models_own_four(self):
        self.assertEqual(slider.heat(4), ["muted", "accent", "warn", "error"])

    def test_off_and_on(self):
        self.assertEqual(slider.heat(2), ["muted", "error"])

    def test_one_level_and_none(self):
        self.assertEqual(slider.heat(1), ["muted"])
        self.assertEqual(slider.heat(0), [])

    def test_the_top_is_always_the_error_tone_and_the_bottom_muted(self):
        for n in range(2, 12):
            h = slider.heat(n)
            self.assertEqual(h[0], "muted")
            self.assertEqual(h[-1], "error")
            # It never cools on the way up.
            order = [slider.HEAT.index(r) for r in h]
            self.assertEqual(order, sorted(order))


class TheLayoutWearsIt(unittest.TestCase):
    """Without a look (pure), every level is its role's class, the highlighted
    one the role's bold class, and the ▲ the same."""

    def test_each_level_and_the_mark(self):
        roles = slider.heat(len(LEVELS))
        for sel in range(len(LEVELS)):
            rule, names, _s = slider.lay(LEVELS, sel, 76)
            for i, level in enumerate(LEVELS):
                styles = [c for c, t in names if t.strip() == level]
                want = slider.tone(roles[i], picked=i == sel)
                self.assertEqual(styles, [want], (sel, level))
            mark = [c for c, t in rule if t == "▲"]
            self.assertEqual(mark, [slider.tone(roles[sel], True)])

    def test_the_level_alone_is_still_its_tone(self):
        _r, names, _s = slider.lay(LEVELS, 6, 12)
        picked = [c for c, t in names if t.strip()]
        self.assertEqual(picked, [slider.tone("error", True)])

    def test_the_screen_defines_every_tone_as_its_role(self):
        from tests.test_dialog import _Dialog

        class T(_Dialog):
            def runTest(self):
                pass

        t = T()
        t.setUp()
        self.addCleanup(t.doCleanups)
        styles = t.sc._styles()
        th = t.sc.theme
        for role in slider.HEAT:
            self.assertEqual(styles[f"heat.{role}"], getattr(th, role))
            self.assertEqual(
                styles[f"heat.{role}.pick"], f"{getattr(th, role)} bold"
            )


class TheDimLevelsStillRead(unittest.TestCase):
    FLOOR = 3.5  # muted on the glass, the fitter's line for card words

    def test_every_skin_and_time(self):
        for skin in theme.ORDER:
            for time in theme.TIMES:
                t = theme.get(skin, time)
                for role in slider.HEAT:
                    d = slider.dimmed(t, role)
                    c = cm.contrast(d, t.status_bg)
                    floor = min(
                        self.FLOOR,
                        cm.contrast(t.muted, t.status_bg),
                        cm.contrast(getattr(t, role), t.status_bg),
                    )
                    self.assertGreaterEqual(
                        c + 0.02, floor, (skin, time, role, d)
                    )

    def test_dimmer_than_the_role(self):
        t = theme.get("fool", "night")
        for role in ("accent", "warn", "error"):
            self.assertNotEqual(slider.dimmed(t, role), getattr(t, role))
        self.assertEqual(slider.dimmed(t, "muted"), t.muted)


class _Looked(_Slider):
    """A real Screen, a fake clock and a later() that records."""

    COLS, ROWS = 80, 30

    def setUp(self):
        super().setUp()
        self.clock = [100.0]
        self.sc._now = lambda: self.clock[0]
        self.queue: list[tuple[float, object]] = []
        self.motion = "on"
        self.sc.setting = lambda name, default: (
            self.motion if name == "motion" else default
        )

    def open(self, **settings):
        app = super().open(**settings)
        lk = slider.look(self.sc.dialog)
        lk.later = lambda delay, fn: self.queue.append((delay, fn))
        self.lines()  # the first frame
        return app

    def lines(self):
        return self.sc.dialog._slider_lines()

    def mark_col(self) -> int:
        rule = self.lines()[0]
        return visible_len("".join(t for _c, t in rule).split("▲")[0])

    def drain(self, limit: int = 400) -> int:
        """Run the scheduled frames in order on the fake clock, drawing after
        each, and say how many ran."""
        n = 0
        while self.queue and n < limit:
            delay, fn = self.queue.pop(0)
            self.clock[0] += delay
            fn()
            self.lines()
            n += 1
        return n

    def picked_word(self, level):
        names = self.lines()[1]
        return [
            (c, t)
            for c, t in names
            if t.strip() and ("bold" in c or c.endswith(".pick"))
        ]


class Deep(_Looked):
    """Truecolour, motion on."""

    def setUp(self):
        super().setUp()
        p = _depth(colours.Depth.TRUE)
        p.start()
        self.addCleanup(p.stop)

    def test_the_dim_levels_are_real_mixes_and_the_pick_its_role(self):
        self.open(think="high")
        self.drain()
        real = self.sc.roles.real
        names = self.lines()[1]
        style = dict((t.strip(), c) for c, t in names if t.strip())
        self.assertEqual(style["high"], slider.tone("warn", True))
        self.assertEqual(style["low"], f"fg:{slider.dimmed(real, 'accent')}")
        self.assertEqual(style["max"], f"fg:{slider.dimmed(real, 'error')}")
        self.assertEqual(style["none"], f"fg:{real.muted}")

    def test_the_mark_wears_the_highlighted_levels_colour(self):
        self.open(think="max")
        self.drain()
        rule = self.lines()[0]
        self.assertEqual(
            [c for c, t in rule if t == "▲"], [slider.tone("error", True)]
        )

    def rule_sides(self):
        rule = self.lines()[0]
        at = "".join(t for _c, t in rule).index("▲")
        before, after = [], []
        x = 0
        for c, t in rule:
            if "─" in t:
                (before if x < at else after).append(c)
            x += visible_len(t)
        return before, after

    def test_the_rule_carries_the_ramp_up_to_the_mark(self):
        self.open(think="max")
        self.drain()
        real = self.sc.roles.real
        before, after = self.rule_sides()
        self.assertIn(f"fg:{slider.filled(real, 'muted')}", before)
        self.assertIn(f"fg:{slider.filled(real, 'accent')}", before)
        self.assertIn(f"fg:{slider.filled(real, 'warn')}", before)
        # Past the mark the rule is the rule.
        self.assertLessEqual(set(after), {slider.RULE})
        press(self.sc, "left", "left", "left", "left", "left")
        self.lines()  # the frame the key press asks for
        self.drain()
        before, after = self.rule_sides()
        self.assertEqual(set(after), {slider.RULE})
        self.assertNotIn(f"fg:{slider.filled(real, 'warn')}", before)

    def test_the_mark_glides_and_then_nothing_is_scheduled(self):
        self.open(think="medium")
        self.drain()
        self.assertEqual(self.queue, [])
        start = self.mark_col()
        press(self.sc, "right", "right", "right")  # medium → max
        first = self.mark_col()
        self.assertTrue(self.queue, "a move schedules its frames")
        seen = [first]
        while self.queue and len(seen) < 400:
            delay, fn = self.queue.pop(0)
            self.clock[0] += delay
            fn()
            seen.append(self.mark_col())
        end = seen[-1]
        self.assertLess(start, end)
        self.assertLess(first, end, "the first frame is not the last")
        self.assertEqual(seen, sorted(seen), "it only moves one way")
        # Between: some frame stood between the two levels.
        self.assertTrue(any(start < c < end for c in seen), seen)
        # And it lands over max.
        names = "".join(t for _c, t in self.lines()[1])
        i = names.index("max")
        self.assertTrue(i <= end < i + 3)
        self.assertEqual(self.queue, [])
        # The glide itself is a few frames, not seconds.
        self.assertLessEqual(slider.GLIDE_S, 0.3)

    def test_a_shimmer_crosses_the_word_and_then_it_rests(self):
        self.open(think="medium")
        # Mid-window: the word is drawn a cell at a time, bold.
        self.clock[0] += slider.SHIMMER_PERIOD / 2
        names = self.lines()[1]
        cells = self.picked_word("medium")
        self.assertIn("".join(t for _c, t in cells), ("medium", "med"))
        self.assertGreater(len(cells), 1)
        self.assertTrue(all("bold" in c for c, _t in cells))
        self.drain()
        self.assertEqual(self.queue, [])
        # At rest: the word is one fragment, its role's bold class.
        self.assertEqual(
            self.picked_word("medium"),
            [(slider.tone("accent", True), "".join(t for _c, t in cells))],
        )

    def test_a_frame_after_the_close_schedules_nothing(self):
        self.open(think="medium")
        self.assertTrue(self.queue)
        press(self.sc, "escape")
        self.drain()
        self.assertEqual(self.queue, [])

    def test_a_running_turn_keeps_the_word_moving_on_its_own_frames(self):
        self.open(think="medium")
        self.drain()
        self.sc.busy = True
        self.addCleanup(setattr, self.sc, "busy", False)
        self.clock[0] += 0.3
        self.assertGreater(len(self.picked_word("medium")), 1)
        # And nothing of its own is scheduled for that: the tick draws.
        self.assertEqual(self.queue, [])

    def test_every_row_fits_mid_glide(self):
        self.open(think="none")
        press(self.sc, "right", "right", "right", "right")
        self.clock[0] += slider.GLIDE_S / 2
        for r in self.grid():
            self.assertLessEqual(visible_len(r.rstrip()), self.cols)
        for frags in self.lines():
            used = sum(visible_len(t) for _c, t in frags)
            self.assertLessEqual(used, self.cols - 4)


class DeepAtSixty(Deep):
    COLS, ROWS = 60, 24


class MotionOff(_Looked):
    def setUp(self):
        super().setUp()
        self.motion = "off"
        p = _depth(colours.Depth.TRUE)
        p.start()
        self.addCleanup(p.stop)

    def test_the_mark_jumps_and_nothing_is_scheduled(self):
        self.open(think="medium")
        self.lines()
        self.assertEqual(self.queue, [])
        press(self.sc, "right", "right", "right")
        col = self.mark_col()
        names = "".join(t for _c, t in self.lines()[1])
        i = names.index("max")
        self.assertTrue(i <= col < i + 3)
        self.assertEqual(self.queue, [])

    def test_the_word_is_still_and_the_ramp_still_drawn(self):
        self.open(think="high")
        self.assertEqual(
            self.picked_word("high"), [(slider.tone("warn", True), "high")]
        )
        real = self.sc.roles.real
        style = dict((t.strip(), c) for c, t in self.lines()[1] if t.strip())
        self.assertEqual(style["low"], f"fg:{slider.dimmed(real, 'accent')}")


class Shallow(_Looked):
    """Sixteen colours: no gradient, no shimmer, no glide, classes only."""

    DEPTH = colours.Depth.C16

    def setUp(self):
        super().setUp()
        p = _depth(self.DEPTH)
        p.start()
        self.addCleanup(p.stop)

    def test_only_role_classes_are_drawn(self):
        self.open(think="medium")
        press(self.sc, "right")
        for frags in self.lines()[:2]:
            for c, _t in frags:
                self.assertNotIn("#", c, c)
        self.assertEqual(self.queue, [])

    def test_the_mark_and_the_bold_still_say_which(self):
        self.open(think="xhigh")
        rule, names = self.lines()[:2]
        self.assertEqual(
            [c for c, t in rule if t == "▲"], [slider.tone("warn", True)]
        )
        self.assertIn("bold", self.sc._styles()["heat.warn.pick"])
        self.assertEqual(
            self.picked_word("xhigh"), [(slider.tone("warn", True), "xhigh")]
        )


class NoColour(Shallow):
    DEPTH = colours.Depth.NONE


if __name__ == "__main__":
    unittest.main()
