"""Light that moves on what is working, and nothing else."""

from __future__ import annotations

import os
import threading
import unittest
from pathlib import Path
from unittest import mock

from yvsai.ui import motion

BASE, PEAK = "#2C4A5C", "#B8E3F5"


def cells(frags) -> int:
    return sum(len(t) for _, t in frags)


class TheShimmer(unittest.TestCase):
    def test_it_spells_its_text_one_cell_each(self):
        out = motion.shimmer("Bash…", 0.3, BASE, PEAK)
        self.assertEqual("".join(ch for _, ch in out), "Bash…")
        self.assertEqual(len(out), len("Bash…"))

    def test_the_highlight_moves_forward(self):
        def brightest(now):
            out = motion.shimmer("Percolating", now, BASE, PEAK)
            levels = [motion.level_of(st) for st, _ in out]
            return levels.index(max(levels))

        self.assertGreater(brightest(0.9), brightest(0.4))

    def test_no_peak_is_no_light(self):
        out = motion.shimmer("Bash", 0.7, BASE, BASE)
        self.assertEqual({st for st, _ in out}, {f"fg:{BASE}"})


class TheSweepAndTheSheen(unittest.TestCase):
    def test_a_sweep_covers_its_cells_in_few_runs(self):
        out = motion.sweep(80, 1.1, BASE, PEAK)
        self.assertEqual(cells(out), 80)
        self.assertTrue(all(set(t) == {"━"} for _, t in out))
        self.assertLessEqual(len({st for st, _ in out}), motion.LEVELS)

    def test_the_band_travels(self):
        a = motion.sweep(80, 0.5, BASE, PEAK)
        b = motion.sweep(80, 1.5, BASE, PEAK)
        self.assertNotEqual(a, b)

    def test_the_sheen_is_brightest_in_the_middle_and_kept(self):
        out = motion.sheen(60, BASE, PEAK)
        self.assertEqual(cells(out), 60)
        per_cell = [motion.level_of(st) for st, t in out for _ in t]
        self.assertGreater(per_cell[30], per_cell[0])
        self.assertGreater(per_cell[30], per_cell[-1])
        self.assertIs(motion.sheen(60, BASE, PEAK), out)


class TheGlint(unittest.TestCase):
    def test_one_sweep_then_rest(self):
        during = motion.glint(40, since=10.0, now=10.4, base=BASE, peak=PEAK)
        self.assertEqual(cells(during), 40)
        self.assertGreater(len({st for st, _ in during}), 1)
        self.assertIsNone(
            motion.glint(40, since=10.0, now=11.0, base=BASE, peak=PEAK)
        )


class NothingRunsOnItsOwn(unittest.TestCase):
    def test_the_module_has_no_clock_of_its_own(self):
        src = Path(motion.__file__).read_text()
        for word in ("threading", "Timer", "sleep(", "asyncio"):
            with self.subTest(word=word):
                self.assertNotIn(word, src)


def _screen(setting=None):
    from tests.test_role_colours_screen import screen

    from yvsai.ui import theme

    sc, tr, out, ctx = screen(theme.get("fool", "night"))
    sc.setting = lambda name, default: (setting or {}).get(name, default)
    return sc, ctx


class _OnScreen(unittest.TestCase):
    setting: dict = {}

    def setUp(self):
        env = mock.patch.dict(os.environ, {"COLORTERM": "truecolor"})
        env.start()
        self.addCleanup(env.stop)
        self.sc, ctx = _screen(self.setting)
        self.addCleanup(ctx.__exit__, None, None, None)

    def rule_at(self, now):
        with mock.patch.object(self.sc, "_now", return_value=now):
            return self.sc._opening_rule(80)

    def running(self):
        self.sc._spin_elapsed = 5.0
        self.sc._spin_word = "Bash"


class WhileACallRuns(_OnScreen):
    def test_the_word_and_the_fill_move(self):
        self.running()
        self.assertNotEqual(self.rule_at(100.2), self.rule_at(100.9))

    def test_the_text_is_what_it_was(self):
        self.running()
        moving = "".join(t for _, t in self.rule_at(100.4))
        self.sc.setting = lambda n, d: "off" if n == "motion" else d
        still = "".join(t for _, t in self.rule_at(100.4))
        self.assertEqual(moving, still)

    def test_the_closing_rule_is_lit_and_reads_the_same(self):
        lit = self.sc._closing_rule(80)
        plain = self.sc._closing_rule_frags(80)
        self.assertEqual(
            "".join(t for _, t in lit), "".join(t for _, t in plain)
        )
        self.assertGreater(len(lit), len(plain))

    def test_the_eye_does_not_move(self):
        self.running()
        eye = self.sc.theme.eye

        def eye_frag(now):
            return next(f for f in self.rule_at(now) if eye in f[1])

        self.assertEqual(eye_frag(100.2), eye_frag(100.9))


class WhileItCompacts(_OnScreen):
    def setUp(self):
        super().setUp()
        from yvsai.ui import render

        render.compacting_begin(turns=40, before=90_000, budget=4_000)
        self.addCleanup(render.compacting_end)
        self.running()

    def test_the_word_shimmers_and_reads_the_same(self):
        a, b = self.rule_at(100.2), self.rule_at(100.9)
        self.assertNotEqual(a, b)
        self.assertIn("compacting", "".join(t for _, t in a))
        self.sc.setting = lambda n, d: "off" if n == "motion" else d
        self.assertEqual(
            "".join(t for _, t in self.rule_at(100.2)),
            "".join(t for _, t in a),
        )


class MotionOff(_OnScreen):
    setting = {"motion": "off"}

    def test_nothing_moves(self):
        self.running()
        self.assertEqual(self.rule_at(100.2), self.rule_at(100.9))

    def test_the_word_is_drawn_as_it_was(self):
        self.running()
        frags = self.rule_at(100.2)
        self.assertIn(("class:status.val", "Bash… · ↑ "), frags)

    def test_the_still_sheen_stays(self):
        idle = self.rule_at(100.2)
        self.assertGreater(len({st for st, _ in idle}), 2)


class TheCardsRim(_OnScreen):
    def put_card(self, at):
        self.sc._appr = {
            "command": "rm -rf build",
            "description": "",
            "asker": None,
            "labels": {},
        }
        self.sc._card_shown_at = at

    def top(self, now):
        with mock.patch.object(self.sc, "_now", return_value=now):
            frags = self.sc._approval_fragments()
        row = []
        for f in frags:
            if f[1] == "\n":
                break
            row.append(f)
        return row

    def test_it_glints_once_and_rests(self):
        self.put_card(50.0)
        during = self.top(50.3)
        after = self.top(52.0)
        self.assertGreater(len(during), len(after))
        self.assertEqual(after[-1][0], "class:card.rim")
        self.assertEqual(
            "".join(t for _, t in during), "".join(t for _, t in after)
        )


class SixteenColours(_OnScreen):
    def test_no_gradient_at_all(self):
        with mock.patch.dict(os.environ, {"COLORTERM": "", "TERM": "xterm"}):
            self.running()
            frags = self.rule_at(100.2)
        self.assertFalse(any(st.startswith("fg:") for st, _ in frags))


class AnIdleScreenStartsNothing(unittest.TestCase):
    def test_building_and_drawing_a_screen_starts_no_thread(self):
        # New threads only: another module's daemon ending between the
        # two reads is not this screen's doing.
        before = set(threading.enumerate())
        sc, ctx = _screen()
        self.addCleanup(ctx.__exit__, None, None, None)
        sc._opening_rule(80)
        self.assertEqual(set(threading.enumerate()) - before, set())


if __name__ == "__main__":
    unittest.main()
