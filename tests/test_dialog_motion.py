"""A dialog's motion: the slider's shimmer on every highlight, a short rise."""

from __future__ import annotations

import unittest
from unittest import mock

from yvsai.ui import colours
from yvsai.ui import dialog as D

from tests.dialog_rig import Rig, press


def _depth(depth):
    return mock.patch.object(colours, "detect", return_value=depth)


LABELS = ("First choice", "Second choice", "Third choice")


class _Moving(Rig):
    DEPTH = colours.Depth.TRUE
    MOTION = "on"

    def setUp(self):
        super().setUp()
        p = _depth(self.DEPTH)
        p.start()
        self.addCleanup(p.stop)
        self.clock = [100.0]
        self.sc._now = lambda: self.clock[0]
        self.sc.setting = lambda name, default: (
            self.MOTION if name == "motion" else default
        )
        self.queue: list[tuple[float, object]] = []
        self.sc.dialog.later = lambda delay, fn: self.queue.append((delay, fn))

    def open(self):
        rows = [
            D.Row(f"r{i}", label, D.PICK, line=lambda v: f"/x {v}")
            for i, label in enumerate(LABELS)
        ]
        self.sc.dialog.open(D.Spec("Things", [("", rows)]))
        self.grid()

    def drain(self, limit: int = 400) -> int:
        n = 0
        while self.queue and n < limit:
            delay, fn = self.queue.pop(0)
            self.clock[0] += delay
            fn()
            self.grid()
            n += 1
        return n

    def label_frags(self, label: str):
        """The fragments the highlighted label is drawn in."""
        frags = self.sc.dialog._body()
        whole = [(s, t) for s, t in frags if t.startswith(label)]
        if whole:
            return whole
        # A cell at a time: the label's characters, one fragment each,
        # each after the pointer.
        text = "".join(t for _s, t in frags)
        at = text.index(label)
        out, x = [], 0
        for s, t in frags:
            if at <= x < at + len(label):
                out.append((s, t))
            x += len(t)
        return out


class WithMotion(_Moving):
    def test_the_label_shimmers_after_a_move_then_rests(self):
        self.open()
        self.drain()
        self.assertEqual(self.queue, [])
        rest = self.label_frags("First choice")
        self.assertEqual(len(rest), 1, rest)
        self.assertIn("picker.label.on", rest[0][0])
        press(self.sc, "down")
        self.grid()
        self.assertTrue(self.queue, "a move schedules its frames")
        lit = self.label_frags("Second choice")
        self.assertGreater(len(lit), 1, lit)
        self.assertTrue(all(len(t) == 1 for _s, t in lit), lit)
        self.drain()
        self.assertEqual(self.queue, [])
        rest = self.label_frags("Second choice")
        self.assertEqual(len(rest), 1, rest)
        self.assertIn("picker.label.on", rest[0][0])

    def test_the_label_shimmers_as_it_opens(self):
        self.open()
        lit = self.label_frags("First choice")
        self.assertGreater(len(lit), 1, lit)

    def test_rise_on_open(self):
        self.open()
        dlg = self.sc.dialog
        first = dlg.body_rows()
        self.assertEqual(len(self.queue), 2, "the rise and the shimmer")
        heights = [first]
        while self.queue:
            delay, fn = self.queue.pop(0)
            self.clock[0] += delay
            fn()
            heights.append(dlg.body_rows())
        full = heights[-1]
        rose = sorted(set(heights))
        self.assertEqual(rose[-1], full)
        self.assertEqual(len([h for h in rose if h < full]), D.RISE_FRAMES - 1)
        self.assertLessEqual(first, -(-full // D.RISE_FRAMES) + 1)
        self.assertEqual(heights, sorted(heights), "it only rises")
        self.assertEqual(self.queue, [])

    def test_a_rising_dialog_keeps_its_floor(self):
        self.open()
        rows = self.grid()
        self.assertTrue([r for r in rows if r.lstrip().startswith("└")])

    def test_a_closed_dialog_schedules_nothing_more(self):
        self.open()
        self.sc.dialog.close()
        self.drain()
        self.assertEqual(self.queue, [])

    def test_a_card_over_it_holds_still(self):
        # A frame the rise asks for after the dialog has gone is a step
        # that ends the chain, never a resize of a dialog nobody sees.
        self.open()
        self.sc.dialog.close()
        self.sc.dialog.open(D.Spec("Other", [("", [])]))
        self.grid()
        self.drain()
        self.assertIsNone(self.sc.dialog._rise)


class NoLoopToStepOn(_Moving):
    """With no running loop there is no frame to rise on: the dialog is whole
    at once rather than held a third of the way up for good."""

    def setUp(self):
        super().setUp()
        self.sc.dialog.later = None

    def test_a_rise_that_cannot_be_scheduled_is_whole(self):
        self.open()
        self.assertIsNone(self.sc.dialog._rise)


class MotionOff(_Moving):
    MOTION = "off"

    def test_motion_off_is_still(self):
        self.open()
        self.assertEqual(self.queue, [])
        self.assertIsNone(self.sc.dialog._rise)
        rest = self.label_frags("First choice")
        self.assertEqual(len(rest), 1, rest)
        press(self.sc, "down")
        self.grid()
        self.assertEqual(self.queue, [])
        self.assertEqual(len(self.label_frags("Second choice")), 1)


class SixteenColours(_Moving):
    DEPTH = colours.Depth.C16

    def test_sixteen_colours_is_still(self):
        self.open()
        self.assertEqual(self.queue, [])
        self.assertIsNone(self.sc.dialog._rise)
        press(self.sc, "down")
        self.grid()
        self.assertEqual(self.queue, [])
        self.assertEqual(len(self.label_frags("Second choice")), 1)


if __name__ == "__main__":
    unittest.main()
