"""What a failed request means, decided in one place and without a socket."""

from __future__ import annotations

import socket
import ssl
import unittest
import urllib.error

from yvsai.core import apierr


class TheRetryCurve(unittest.TestCase):
    """1s, 1s, then a minute more each time, capped at five."""

    def test_the_first_two_are_immediate(self):
        self.assertEqual(apierr.delay_for(1), 1)
        self.assertEqual(apierr.delay_for(2), 1)

    def test_then_it_steps_to_a_minute(self):
        self.assertEqual(apierr.delay_for(3), 60)

    def test_and_climbs_by_a_minute_each_time(self):
        self.assertEqual(apierr.delay_for(4), 120)
        self.assertEqual(apierr.delay_for(5), 180)
        self.assertEqual(apierr.delay_for(6), 240)

    def test_and_stops_climbing_at_five_minutes(self):
        self.assertEqual(apierr.delay_for(7), 300)
        self.assertEqual(apierr.delay_for(8), 300)
        self.assertEqual(apierr.delay_for(99), 300)

    def test_a_providers_own_number_wins_when_it_is_longer(self):
        """Retry-After is about their bucket; the curve is a guess."""
        self.assertEqual(apierr.delay_for(1, retry_after=45), 45)

    def test_but_never_shortens_the_wait_below_the_curve(self):
        """A `Retry-After: 1` on the ninth attempt is a provider that has not
        noticed it is broken."""
        self.assertEqual(apierr.delay_for(9, retry_after=1), 300)

    def test_a_nonsense_retry_after_is_ignored(self):
        for bad in (-5, 0, 10**9):
            self.assertLessEqual(apierr.delay_for(3, retry_after=bad), 300)


class StatusCodesThatShouldWait(unittest.TestCase):
    def verdict(self, status, body="", headers=None):
        return apierr.from_http(status, body, headers or {})

    def test_a_rate_limit_retries(self):
        v = self.verdict(429, "Rate limit reached for gpt-4 in org-x")
        self.assertTrue(v.retryable)
        self.assertEqual(v.kind, "rate")

    def test_a_rate_limit_carries_the_providers_own_delay(self):
        v = self.verdict(429, "slow down", {"Retry-After": "30"})
        self.assertEqual(v.retry_after, 30)

    def test_a_retry_after_date_does_not_crash_it(self):
        """Some send an HTTP-date rather than seconds."""
        v = self.verdict(
            429, "x", {"Retry-After": "Wed, 21 Oct 2026 07:28:00 GMT"}
        )
        self.assertTrue(v.retryable)

    def test_the_server_faults_retry(self):
        for code in (500, 502, 503, 504):
            with self.subTest(code=code):
                v = self.verdict(code, "internal error")
                self.assertTrue(v.retryable, code)
                self.assertEqual(v.kind, "server")

    def test_529_overloaded_retries(self):
        v = self.verdict(529, "overloaded_error")
        self.assertTrue(v.retryable)

    def test_an_unknown_five_hundred_retries(self):
        """The default on that side of the line is to wait."""
        self.assertTrue(self.verdict(507, "").retryable)

    def test_a_request_timeout_retries(self):
        self.assertTrue(self.verdict(408, "").retryable)


class StatusCodesThatMustNotWait(unittest.TestCase):
    def verdict(self, status, body="", headers=None):
        return apierr.from_http(status, body, headers or {})

    def test_a_rejected_key_is_final(self):
        v = self.verdict(401, "Incorrect API key provided")
        self.assertFalse(v.retryable)
        self.assertEqual(v.kind, "auth")

    def test_and_says_where_to_put_a_new_one(self):
        v = self.verdict(401, "Incorrect API key provided")
        self.assertIn("/provider key", v.action)

    def test_a_missing_model_is_final_and_points_at_the_list(self):
        v = self.verdict(404, "The model `gpt-9` does not exist")
        self.assertFalse(v.retryable)
        self.assertEqual(v.kind, "not_found")
        self.assertIn("/models", v.action)

    def test_no_credit_is_final(self):
        v = self.verdict(402, "Insufficient credits")
        self.assertFalse(v.retryable)
        self.assertEqual(v.kind, "billing")

    def test_a_malformed_request_is_final(self):
        v = self.verdict(400, "messages: tool_call_id not found")
        self.assertFalse(v.retryable)

    def test_a_forbidden_request_is_final(self):
        self.assertFalse(self.verdict(403, "unsupported_country").retryable)

    def test_a_payload_too_large_is_final(self):
        v = self.verdict(413, "request entity too large")
        self.assertFalse(v.retryable)
        self.assertEqual(v.kind, "too_big")

    def test_an_unprocessable_request_is_final(self):
        self.assertFalse(self.verdict(422, "invalid schema").retryable)


class TheTwoKindsOf429(unittest.TestCase):
    """The one that matters most."""

    def test_an_exhausted_quota_does_not_retry(self):
        v = apierr.from_http(
            429,
            "You exceeded your current quota, please check your plan and "
            "billing details",
        )
        self.assertFalse(v.retryable)
        self.assertEqual(v.kind, "quota")

    def test_insufficient_quota_by_code_does_not_retry(self):
        v = apierr.from_http(429, '{"code": "insufficient_quota"}')
        self.assertFalse(v.retryable)

    def test_out_of_credits_does_not_retry(self):
        v = apierr.from_http(429, "Your credit balance is too low")
        self.assertFalse(v.retryable)

    def test_a_plain_rate_limit_still_retries(self):
        """The control."""
        v = apierr.from_http(429, "Rate limit reached: 3 requests per minute")
        self.assertTrue(v.retryable)


class TheThirdKindOf429(unittest.TestCase):
    """A cooldown: a 429 that clears, but not today."""

    COOLDOWN = (
        '{"error":{"code":"model_cooldown","message":"All credentials for '
        'model claude-opus-5 are cooling down via provider claude",'
        '"reset_seconds":127439,"reset_time":"35h23m58s"}}'
    )
    USAGE = (
        '{"error":{"type":"usage_limit_reached","message":"The usage limit '
        'has been reached","plan_type":"go","resets_at":1790445552,'
        '"resets_in_seconds":2337384}}'
    )

    def test_a_thirty_five_hour_cooldown_does_not_retry(self):
        v = apierr.from_http(429, self.COOLDOWN)
        self.assertFalse(v.retryable)
        self.assertEqual(v.kind, "cooldown")

    def test_and_says_when_it_clears(self):
        """The number was in the body and never on the screen."""
        self.assertIn("35h23m", apierr.from_http(429, self.COOLDOWN).headline)

    def test_a_month_long_usage_limit_does_not_retry(self):
        v = apierr.from_http(429, self.USAGE)
        self.assertFalse(v.retryable)
        self.assertIn("27d", v.headline)

    def test_cooldown_wording_with_no_number_still_stops(self):
        """A cooldown of unknown length is not one to sit through."""
        v = apierr.from_http(429, "all credentials are cooling down")
        self.assertFalse(v.retryable)
        self.assertEqual(v.kind, "cooldown")

    def test_a_short_cooldown_waits_out_its_own_number(self):
        """The number decides, not the wording."""
        v = apierr.from_http(
            429, '{"code":"model_cooldown","reset_seconds":45}'
        )
        self.assertTrue(v.retryable)
        self.assertEqual(v.retry_after, 45)

    def test_a_plain_rate_limit_is_untouched(self):
        """The control."""
        v = apierr.from_http(429, "Rate limit reached: 3 requests per minute")
        self.assertTrue(v.retryable)
        self.assertEqual(v.kind, "rate")

    def test_an_exhausted_quota_is_still_quota(self):
        """Cooldown is the timed kind; `insufficient_quota` never clears at
        all, and the action for one is not the action for the other."""
        v = apierr.from_http(429, '{"code": "insufficient_quota"}')
        self.assertEqual(v.kind, "quota")


class TransportFailures(unittest.TestCase):
    """No HTTP status at all. urllib raises these before a byte arrives."""

    def test_a_read_timeout_retries(self):
        self.assertTrue(apierr.from_transport(TimeoutError()).retryable)

    def test_a_reset_connection_retries(self):
        self.assertTrue(
            apierr.from_transport(ConnectionResetError()).retryable
        )

    def test_a_broken_pipe_retries(self):
        self.assertTrue(apierr.from_transport(BrokenPipeError()).retryable)

    def test_a_tls_failure_retries(self):
        self.assertTrue(apierr.from_transport(ssl.SSLError()).retryable)

    def test_a_name_that_will_not_resolve_retries(self):
        """A laptop with the wifi off is the common case and it clears."""
        e = urllib.error.URLError(
            socket.gaierror(-2, "Name or service not known")
        )
        self.assertTrue(apierr.from_transport(e).retryable)

    def test_a_refused_connection_does_not_retry(self):
        """Nothing is listening."""
        v = apierr.from_transport(ConnectionRefusedError())
        self.assertFalse(v.retryable)
        self.assertIn("/server", v.action)

    def test_an_unknown_oserror_retries(self):
        self.assertTrue(apierr.from_transport(OSError("something")).retryable)

    def test_a_transport_verdict_has_no_status(self):
        self.assertEqual(apierr.from_transport(TimeoutError()).status, 0)


class AnErrorInsideATwoHundred(unittest.TestCase):
    """A gateway that accepts the request and then reports the failure as an
    SSE chunk."""

    def test_a_code_in_the_chunk_is_read_as_the_status(self):
        v = apierr.from_stream_error(
            {"code": 429, "message": "rate limited upstream"}
        )
        self.assertEqual(v.status, 429)
        self.assertTrue(v.retryable)

    def test_a_string_code_is_read_too(self):
        v = apierr.from_stream_error({"code": "503", "message": "no capacity"})
        self.assertTrue(v.retryable)

    def test_a_chunk_with_no_code_surfaces_rather_than_retrying(self):
        v = apierr.from_stream_error({"message": "something went wrong"})
        self.assertFalse(v.retryable)
        self.assertIn("something went wrong", str(v))

    def test_the_message_survives_into_what_is_shown(self):
        v = apierr.from_stream_error({"code": 429, "message": "upstream busy"})
        self.assertIn("upstream busy", str(v))

    def test_a_bare_string_is_tolerated(self):
        self.assertFalse(apierr.from_stream_error("boom").retryable)

    # A gateway that renames tools to its own alias scheme can stream and
    # then fail to reverse its own rename.
    _ALIAS_ERR = (
        "restore Claude OAuth tool name from streaming response: cannot "
        'restore Claude OAuth MCP tool alias "mcp__select_sight__ig_comments"'
        ": no unique request-local match"
    )

    def test_a_tool_alias_routing_failure_is_named_as_the_providers(self):
        v = apierr.from_stream_error(self._ALIAS_ERR)
        self.assertFalse(v.retryable)  # re-sending the same call cannot help
        text = str(apierr.ApiError(v)).lower()
        self.assertIn("not your call", text)
        self.assertIn("switch provider", text)
        # The provider's own words survive verbatim for the user
        # reading.
        self.assertIn("no unique request-local match", str(v))

    def test_it_arrives_the_same_way_wrapped_in_an_error_chunk(self):
        v = apierr.from_stream_error({"error": {"message": self._ALIAS_ERR}})
        self.assertIn("not your call", str(v).lower())

    def test_an_ordinary_mid_stream_error_is_not_mistaken_for_it(self):
        for msg in ("rate limited upstream", "internal server error"):
            v = apierr.from_stream_error(msg)
            self.assertNotIn("not your call", str(v).lower())
            self.assertEqual(v.tool, "")

    def test_the_verdict_carries_the_tool_the_model_named(self):
        """The verdict names the tool so the turn can give that answer itself."""
        self.assertEqual(
            apierr.from_stream_error(self._ALIAS_ERR).tool, "ig_comments"
        )
        flat = self._ALIAS_ERR.replace(
            "mcp__select_sight__ig_comments",
            "mcp__select_sight__newsfetch__ig_comments",
        )
        self.assertEqual(
            apierr.from_stream_error(flat).tool, "newsfetch__ig_comments"
        )


class WhatReachesTheScreen(unittest.TestCase):
    def test_the_status_number_is_in_it(self):
        e = apierr.ApiError(apierr.from_http(401, "Incorrect API key"))
        self.assertIn("401", str(e))

    def test_the_providers_own_words_survive(self):
        """A 400 naming a tool_call_id is the only thing that can be acted on,
        and `overflow_limit` parses this string for the window size."""
        body = "This model's maximum context length is 128000 tokens"
        e = apierr.ApiError(apierr.from_http(400, body))
        self.assertIn("128000", str(e))

    def test_the_meaning_is_said_in_words_too(self):
        e = apierr.ApiError(apierr.from_http(401, "Incorrect API key"))
        self.assertIn("key", str(e).lower())

    def test_the_action_is_offered(self):
        e = apierr.ApiError(apierr.from_http(404, "no such model"))
        self.assertIn("/models", str(e))

    def test_it_is_still_an_exception_that_can_be_raised(self):
        with self.assertRaises(RuntimeError):
            raise apierr.ApiError(apierr.from_http(500, "boom"))

    def test_the_verdict_is_reachable_from_the_exception(self):
        e = apierr.ApiError(apierr.from_http(503, "busy"))
        self.assertTrue(e.verdict.retryable)


class AStopIsNotAFailure(unittest.TestCase):
    """Esc closes the socket, so the reader raises exactly the OSError a
    dropped connection raises."""

    def test_a_user_stop_never_retries(self):
        self.assertFalse(apierr.user_stop().retryable)

    def test_and_is_marked_as_such(self):
        self.assertEqual(apierr.user_stop().kind, "user_stop")
