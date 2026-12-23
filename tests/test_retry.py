"""Waiting, and knowing when to stop waiting."""

from __future__ import annotations

import unittest

from yvsai.core import apierr
from yvsai.core.apierr import ApiError


def final():
    return ApiError(apierr.from_http(401, "bad key"))


def transient():
    return ApiError(apierr.from_http(503, "busy"))


def dropped(partial="half"):
    v = apierr.Verdict(
        kind="truncated_stream", retryable=True, mid_stream=True
    )
    return ApiError(v, partial)


class _Loop(unittest.TestCase):
    def setUp(self):
        self.waits: list[int] = []
        self.rewinds = 0
        self.announced: list[tuple] = []
        self.interrupt_after = None  # wait number that returns "stopped"
        self.stop = False

    def wait(self, secs):
        self.waits.append(secs)
        if (
            self.interrupt_after is not None
            and len(self.waits) >= self.interrupt_after
        ):
            self.stop = True
        return self.stop

    def rewind(self):
        self.rewinds += 1

    def announce(self, attempt, delay, verdict):
        self.announced.append((attempt, delay, verdict.kind))

    def drive(self, outcomes):
        """`outcomes` is a list of exceptions to raise, or values to return."""
        seq = list(outcomes)

        def call():
            item = seq.pop(0)
            if isinstance(item, BaseException):
                raise item
            return item

        return apierr.run_with_retry(
            call,
            wait=self.wait,
            rewind=self.rewind,
            announce=self.announce,
            stopped=lambda: self.stop,
        )


class WhenItSucceeds(_Loop):
    def test_a_first_attempt_that_works_waits_for_nothing(self):
        result, attempts = self.drive(["the answer"])
        self.assertEqual(result, "the answer")
        self.assertEqual(attempts, 1)
        self.assertEqual(self.waits, [])

    def test_and_rewinds_nothing(self):
        self.drive(["fine"])
        self.assertEqual(self.rewinds, 0)

    def test_a_retry_that_works_returns_the_second_result(self):
        result, attempts = self.drive([transient(), "second time"])
        self.assertEqual(result, "second time")
        self.assertEqual(attempts, 2)

    def test_and_waited_once_on_the_curve(self):
        self.drive([transient(), "ok"])
        self.assertEqual(self.waits, [apierr.delay_for(1)])

    def test_and_discarded_what_the_failed_attempt_printed(self):
        self.drive([transient(), "ok"])
        self.assertEqual(self.rewinds, 1)

    def test_the_curve_is_followed_across_several_failures(self):
        self.drive([transient(), transient(), transient(), "ok"])
        self.assertEqual(self.waits, [1, 1, 60])


class WhenWaitingCannotHelp(_Loop):
    def test_a_final_error_is_raised_at_once(self):
        with self.assertRaises(ApiError):
            self.drive([final(), "never reached"])

    def test_and_nothing_was_waited_on(self):
        with self.assertRaises(ApiError):
            self.drive([final()])
        self.assertEqual(self.waits, [])

    def test_and_nothing_was_rewound(self):
        """A final error keeps whatever arrived."""
        with self.assertRaises(ApiError):
            self.drive([final()])
        self.assertEqual(self.rewinds, 0)

    def test_the_error_that_comes_out_is_the_one_that_went_in(self):
        e = final()
        with self.assertRaises(ApiError) as cm:
            self.drive([e])
        self.assertIs(cm.exception, e)


class MidStreamFailuresAreCapped(_Loop):
    """Before the first byte a retry is free."""

    def test_it_gives_up_after_three(self):
        with self.assertRaises(ApiError):
            self.drive([dropped(), dropped(), dropped(), dropped()])
        self.assertEqual(len(self.waits), 2)

    def test_the_partial_from_the_last_attempt_survives_on_the_error(self):
        with self.assertRaises(ApiError) as cm:
            self.drive([dropped("first"), dropped("second"), dropped("third")])
        self.assertEqual(cm.exception.partial, "third")

    def test_the_cap_counts_consecutive_drops_not_total_ones(self):
        """Four drops in one run, but a 503 in the middle clears the count."""
        result, _attempts = self.drive(
            [dropped(), transient(), dropped(), dropped(), "recovered"]
        )
        self.assertEqual(result, "recovered")

    def test_a_pre_stream_failure_is_not_capped(self):
        """Twelve 503s in a row still retry: nothing was billed for any of
        them."""
        outcomes = [transient()] * 12 + ["ok"]
        _result, attempts = self.drive(outcomes)
        self.assertEqual(attempts, 13)


class AStopEndsIt(_Loop):
    def test_an_interrupt_during_the_wait_stops_retrying(self):
        self.interrupt_after = 1
        with self.assertRaises(ApiError):
            self.drive([transient(), transient(), transient()])
        self.assertEqual(len(self.waits), 1)

    def test_a_stop_before_the_first_retry_never_waits(self):
        self.stop = True
        with self.assertRaises(ApiError):
            self.drive([transient(), "unreachable"])
        self.assertEqual(self.waits, [])


class WhatItTellsTheScreen(_Loop):
    def test_each_wait_is_announced_before_it_happens(self):
        self.drive([transient(), transient(), "ok"])
        self.assertEqual(len(self.announced), 2)

    def test_the_announcement_carries_the_attempt_and_the_delay(self):
        self.drive([transient(), "ok"])
        attempt, delay, kind = self.announced[0]
        self.assertEqual(attempt, 1)
        self.assertEqual(delay, 1)
        self.assertEqual(kind, "server")

    def test_a_successful_first_attempt_announces_nothing(self):
        self.drive(["ok"])
        self.assertEqual(self.announced, [])


class ThingsItMustNotSwallow(_Loop):
    def test_an_ordinary_bug_is_not_retried(self):
        """`run_with_retry` catches ApiError and nothing else."""
        with self.assertRaises(TypeError):
            self.drive([TypeError("a real bug")])
        self.assertEqual(self.waits, [])


class TheWaitIsOptional(unittest.TestCase):
    """Every callback has a default, so a caller with no screen gets the
    retries without having to invent a spinner to pass in."""

    def test_it_runs_with_no_callbacks_at_all(self):
        result, attempts = apierr.run_with_retry(lambda: "fine")
        self.assertEqual((result, attempts), ("fine", 1))
