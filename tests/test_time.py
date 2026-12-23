"""Telling the model what time it is, without spending the prefix cache."""

from __future__ import annotations

import re
import sys
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.core import clock  # noqa: E402

STAMP = re.compile(r"\[\d{4}-\d{2}-\d{2} \d{2}:\d{2}(:\d{2})?[^\]]*\]")


class TheStampItself(unittest.TestCase):
    def test_it_carries_a_date_and_a_time(self):
        self.assertRegex(clock.stamp(), STAMP)

    def test_it_names_the_zone(self):
        """ "14:30" is meaningless to a model reasoning about a deadline without
        knowing where the machine is."""
        self.assertTrue(clock.stamp().rstrip("]").split()[-1].isalpha())

    def test_the_short_form_is_time_only(self):
        self.assertRegex(clock.short(), r"^\[\d{2}:\d{2}:\d{2}\]$")

    def test_the_weekday_is_spelled_out_where_there_is_room(self):
        self.assertRegex(
            clock.session_line(), r"(Mon|Tue|Wed|Thu|Fri|Sat|Sun)"
        )

    def test_the_session_line_says_it_is_the_start_not_now(self):
        """Presenting it as the current time is how a model confidently reports
        the wrong hour."""
        self.assertIn("session started", clock.session_line().lower())


class ThePrefixMustNotMove(unittest.TestCase):
    """The regression this whole design is arranged around."""

    def test_two_environment_blocks_a_moment_apart_are_identical(self):
        import yvsai.app as app_mod

        class Stub:
            _started_at = time.time()
            _env_block = app_mod.Repl._env_block

        first = Stub()._env_block()
        time.sleep(1.1)
        second = Stub()._env_block()
        self.assertEqual(
            first, second, "a clock in the prefix breaks the cache"
        )

    def test_the_environment_block_has_no_seconds_in_it(self):
        import yvsai.app as app_mod

        class Stub:
            _started_at = time.time()
            _env_block = app_mod.Repl._env_block

        self.assertNotRegex(Stub()._env_block(), r"\d{2}:\d{2}:\d{2}")

    def test_it_does_carry_the_date(self):
        import yvsai.app as app_mod

        class Stub:
            _started_at = time.time()
            _env_block = app_mod.Repl._env_block

        self.assertIn(time.strftime("%Y-%m-%d"), Stub()._env_block())


class WhatGetsStamped(unittest.TestCase):
    def test_a_user_message_is_stamped(self):
        self.assertRegex(clock.stamp_user("hello"), STAMP)

    def test_the_message_itself_is_untouched(self):
        out = clock.stamp_user("what time is it")
        self.assertIn("what time is it", out)


if __name__ == "__main__":
    unittest.main()
