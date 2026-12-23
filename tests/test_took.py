"""How long something took, said one way everywhere."""

from __future__ import annotations

import inspect
import unittest

from yvsai.core import clock


class Took(unittest.TestCase):
    def test_under_a_minute_keeps_its_tenths(self):
        self.assertEqual(clock.took(0.04), "0.0s")
        self.assertEqual(clock.took(17.24), "17.2s")
        self.assertEqual(clock.took(59.94), "59.9s")

    def test_a_minute_is_reached_by_rounding_too(self):
        self.assertEqual(clock.took(59.96), "1m00s")
        self.assertEqual(clock.took(60), "1m00s")

    def test_minutes_and_seconds(self):
        self.assertEqual(clock.took(83), "1m23s")
        self.assertEqual(clock.took(117.5), "1m57s")
        self.assertEqual(clock.took(304.8), "5m04s")
        self.assertEqual(clock.took(3599.4), "59m59s")

    def test_hours(self):
        self.assertEqual(clock.took(3600), "1h00m00s")
        self.assertEqual(clock.took(5025), "1h23m45s")
        self.assertEqual(clock.took(90000), "25h00m00s")

    def test_whole_seconds_for_a_live_clock(self):
        self.assertEqual(clock.took(17.6, tenths=False), "17s")
        self.assertEqual(clock.took(61, tenths=False), "1m01s")
        self.assertEqual(clock.took(3725, tenths=False), "1h02m05s")

    def test_what_is_not_a_number_is_nothing_taken(self):
        self.assertEqual(clock.took(None), "0.0s")
        self.assertEqual(clock.took(-3), "0.0s")
        self.assertEqual(clock.took("x"), "0.0s")


class EveryRowSaysItThatWay(unittest.TestCase):
    def test_the_rows_ask_the_one_function(self):
        from yvsai.core import client, session
        from yvsai.ui import render, screen, steps

        for what in (
            render.turn_footer,
            render,
            session,
            client.Stats,
            steps._secs,
            screen,
        ):
            self.assertIn("took(", inspect.getsource(what), what)

    def test_no_row_formats_its_own_tenths(self):
        from yvsai.core import session
        from yvsai.ui import render

        for mod in (render, session):
            self.assertNotIn(':.1f}s"', inspect.getsource(mod), mod.__name__)

    def test_a_call_of_two_minutes(self):
        from yvsai.ui import steps

        self.assertEqual(steps._secs(117.5), "1m57s")
        self.assertEqual(steps._secs(5025), "1h23m45s")
        self.assertEqual(steps._secs(0.4), "")


if __name__ == "__main__":
    unittest.main()
