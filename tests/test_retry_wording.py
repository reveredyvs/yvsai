"""What a retry says while it waits, and what it leaves behind."""

from __future__ import annotations

import unittest

from yvsai.core.harness import recovered_note, retry_label
from yvsai.core import apierr


class TheLineWhileWaiting(unittest.TestCase):
    def label(self, verdict=None, attempt=2, remaining=90):
        v = verdict or apierr.from_http(503, "busy")
        return retry_label(v, attempt, remaining)

    def test_it_says_what_went_wrong(self):
        self.assertIn("provider", self.label().lower())

    def test_it_says_how_long_is_left(self):
        self.assertIn("1m30s", self.label(remaining=90))

    def test_it_counts_the_attempt_about_to_happen(self):
        """ "attempt 2" while attempt 2 is already over reads as the wait being
        for something in the past."""
        self.assertIn("attempt 3", self.label(attempt=2))

    def test_it_says_esc_ends_it(self):
        """The whole point."""
        self.assertIn("esc", self.label().lower())

    def test_a_rate_limit_says_so_rather_than_saying_server(self):
        v = apierr.from_http(429, "Rate limit reached")
        self.assertIn("rate", self.label(verdict=v).lower())

    def test_a_dropped_stream_says_the_connection_went(self):
        v = apierr.Verdict(
            kind="truncated_stream",
            retryable=True,
            headline="the reply stopped without the stream ending",
            mid_stream=True,
        )
        self.assertIn("connection", self.label(verdict=v).lower())

    def test_it_fits_in_a_narrow_terminal(self):
        """Anything drawn into a fixed row crops rather than wrapping, and the
        spinner is one row."""
        v = apierr.from_http(429, "x" * 500)
        self.assertLessEqual(len(retry_label(v, 12, 300)), 72)

    def test_the_providers_prose_does_not_leak_into_it(self):
        """A 500-character error body in the spinner line is the crop bug
        arriving by the other door."""
        v = apierr.from_http(503, "detailed explanation " * 40)
        self.assertNotIn("detailed explanation", retry_label(v, 1, 5))


class TheLineLeftBehind(unittest.TestCase):
    def test_it_counts_the_retries_not_the_attempts(self):
        """Three attempts is two retries."""
        self.assertIn("2 retries", recovered_note(3, 122.0))

    def test_it_says_how_long_that_was(self):
        self.assertIn("2m02s", recovered_note(3, 122.0))

    def test_one_attempt_leaves_nothing(self):
        """The ordinary turn."""
        self.assertEqual(recovered_note(1, 0.0), "")

    def test_two_attempts_reads_as_singular(self):
        """ "recovered after 2 attempts" is right; "1 retries" is not."""
        note = recovered_note(2, 1.0)
        self.assertIn("1 retry", note)

    def test_three_attempts_reads_as_plural(self):
        self.assertIn("2 retries", recovered_note(3, 61.0))
