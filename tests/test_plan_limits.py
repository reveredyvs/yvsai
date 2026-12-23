"""A subscription's 5-hour and weekly windows, read where they are kept."""

from __future__ import annotations

import json
import os
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from yvsai.core import planlimits as PL

NOW = 1787279282.0

CODEX_RECORD = {
    "observed_at": "2026-08-21T02:28:02.123456789Z",
    "signals": {
        "X-Codex-Plan-Type": "pro",
        "X-Codex-Primary-Used-Percent": "71",
        "X-Codex-Primary-Window-Minutes": "10080",
        "X-Codex-Primary-Reset-After-Seconds": "309718",
        "X-Codex-Primary-Reset-At": "1787588999",
        "X-Codex-Secondary-Used-Percent": "52.0",
        "X-Codex-Secondary-Window-Minutes": "300",
        "X-Codex-Secondary-Reset-After-Seconds": "12000",
        "X-Codex-Bengalfox-Limit-Name": "GPT-5.3-Codex-Spark",
        "X-Codex-Bengalfox-Secondary-Used-Percent": "35",
        "X-Codex-Credits-Has-Credits": "False",
    },
}

CLAUDE_RECORD = {
    "observed_at": "2026-08-21T02:28:02Z",
    "signals": {
        "Anthropic-Ratelimit-Unified-5h-Status": "allowed",
        "Anthropic-Ratelimit-Unified-5h-Utilization": "0.18",
        "Anthropic-Ratelimit-Unified-5h-Reset": "1787296800",
        "Anthropic-Ratelimit-Unified-7d-Status": "allowed",
        "Anthropic-Ratelimit-Unified-7d-Utilization": "0.53",
        "Anthropic-Ratelimit-Unified-7d-Reset": "1787695200",
        "Anthropic-Ratelimit-Unified-Representative-Claim": "five_hour",
        "Anthropic-Ratelimit-Unified-Status": "allowed",
    },
}

WHAM = {
    "plan_type": "plus",
    "rate_limit": {
        "allowed": True,
        "limit_reached": False,
        "primary_window": {
            "used_percent": 71,
            "limit_window_seconds": 604800,
            "reset_after_seconds": 309718,
            "reset_at": 1787588999,
        },
        "secondary_window": {
            "used_percent": 52,
            "limit_window_seconds": 18000,
            "reset_after_seconds": 12000,
            "reset_at": int(NOW) + 12000,
        },
    },
    "credits": None,
}

# GET https://api.anthropic.com/api/oauth/usage: a percent, and a reset written
# as an ISO time or, defensively, as seconds since the epoch.
OAUTH = {
    "five_hour": {
        "utilization": 18.0,
        "resets_at": "2026-08-21T07:20:00.000000+00:00",
    },
    "seven_day": {"utilization": 39, "resets_at": 1787695200},
    "seven_day_opus": None,
}


def windows(ws):
    return {w.short: (w.used, w.resets, w.reached) for w in ws}


class TheRecord(unittest.TestCase):
    def test_codex_is_a_percent_and_its_windows_are_named_by_length(self):
        ws, seen = PL.from_record("codex", CODEX_RECORD, NOW)
        got = windows(ws)
        # The primary here is the week: named by its 10,080 minutes.
        self.assertEqual(got["wk"][0], 71.0)
        self.assertEqual(got["wk"][1], 1787588999.0)
        self.assertEqual(got["5h"][0], 52.0)
        # A reset given as seconds after the observation.
        self.assertAlmostEqual(got["5h"][1], NOW + 12000, delta=1)
        self.assertAlmostEqual(seen, NOW, delta=1)

    def test_a_model_s_own_limit_is_not_the_plan_s(self):
        """`Bengalfox` is one model's extra window; the plan's two are the
        rows, and a third row would be a limit nobody can name."""
        ws, _ = PL.from_record("codex", CODEX_RECORD, NOW)
        self.assertEqual(sorted(windows(ws)), ["5h", "wk"])

    def test_claude_is_a_fraction(self):
        ws, _ = PL.from_record("claude", CLAUDE_RECORD, NOW)
        got = windows(ws)
        self.assertAlmostEqual(got["5h"][0], 18.0)
        self.assertAlmostEqual(got["wk"][0], 53.0)
        self.assertEqual(got["5h"][1], 1787296800.0)

    def test_a_claude_percent_is_read_as_one(self):
        rec = {
            "signals": {
                "Anthropic-Ratelimit-Unified-5h-Utilization": "52",
                "Anthropic-Ratelimit-Unified-5h-Reset": "1787296800",
            }
        }
        ws, _ = PL.from_record("claude", rec, NOW)
        self.assertEqual(windows(ws)["5h"][0], 52.0)

    def test_rejected_is_reached(self):
        rec = json.loads(json.dumps(CLAUDE_RECORD))
        rec["signals"]["Anthropic-Ratelimit-Unified-5h-Status"] = "rejected"
        rec["signals"]["Anthropic-Ratelimit-Unified-5h-Utilization"] = "1.0"
        ws, _ = PL.from_record("claude", rec, NOW)
        self.assertTrue(windows(ws)["5h"][2])
        self.assertFalse(windows(ws)["wk"][2])

    def test_a_window_whose_reset_has_passed_is_not_known(self):
        """A record from yesterday says nothing of today's window, and "52%
        used" of a window that has since reset is wrong by 52%."""
        ws, _ = PL.from_record("claude", CLAUDE_RECORD, 1787296800.0 + 60)
        self.assertNotIn("5h", windows(ws))
        self.assertIn("wk", windows(ws))

    def test_no_signals_is_no_windows(self):
        self.assertEqual(PL.from_record("codex", {"signals": {}}, NOW)[0], [])
        self.assertEqual(PL.from_record("codex", None, NOW)[0], [])
        self.assertEqual(PL.from_record("codex", "junk", NOW)[0], [])

    def test_a_number_that_is_not_one_is_not_known(self):
        rec = {
            "signals": {
                "X-Codex-Primary-Used-Percent": "lots",
                "X-Codex-Primary-Window-Minutes": "300",
            }
        }
        self.assertEqual(PL.from_record("codex", rec, NOW)[0], [])


class TheVendorPages(unittest.TestCase):
    def test_codex_usage_is_named_by_the_window_s_seconds(self):
        got = windows(PL.from_codex_usage(WHAM, NOW))
        self.assertEqual(got["wk"][:2], (71.0, 1787588999.0))
        self.assertEqual(got["5h"][:2], (52.0, NOW + 12000))

    def test_codex_limit_reached_marks_the_full_window(self):
        body = json.loads(json.dumps(WHAM))
        body["rate_limit"]["limit_reached"] = True
        body["rate_limit"]["secondary_window"]["used_percent"] = 100
        got = windows(PL.from_codex_usage(body, NOW))
        self.assertTrue(got["5h"][2])
        self.assertFalse(got["wk"][2])

    def test_claude_usage_is_a_percent_with_an_iso_or_epoch_reset(self):
        got = windows(PL.from_claude_usage(OAUTH, NOW))
        self.assertEqual(got["5h"][0], 18.0)
        self.assertEqual(got["5h"][1], 1787296800.0)
        self.assertEqual(got["wk"][:2], (39.0, 1787695200.0))

    def test_a_missing_window_is_unknown_and_never_zero(self):
        got = windows(
            PL.from_claude_usage({"five_hour": OAUTH["five_hour"]}, NOW)
        )
        self.assertNotIn("wk", got)
        body = {"five_hour": {"utilization": None, "resets_at": None}}
        self.assertEqual(PL.from_claude_usage(body, NOW), [])

    def test_a_body_that_is_not_one_is_nothing(self):
        for junk in (None, [], "x", {"rate_limit": "x"}, {"five_hour": 3}):
            self.assertEqual(PL.from_codex_usage(junk, NOW), [])
            self.assertEqual(PL.from_claude_usage(junk, NOW), [])


class _UTC(unittest.TestCase):
    def setUp(self):
        self._tz = os.environ.get("TZ")
        os.environ["TZ"] = "UTC"
        time.tzset()

    def tearDown(self):
        if self._tz is None:
            os.environ.pop("TZ", None)
        else:
            os.environ["TZ"] = self._tz
        time.tzset()


class TheWords(_UTC):
    def test_a_plan_is_named_as_the_person_bought_it(self):
        self.assertEqual(PL.plan_name("codex"), "ChatGPT plan")
        self.assertEqual(PL.plan_name("claude"), "Claude plan")
        self.assertEqual(PL.plan_name("antigravity"), "Google plan")
        self.assertEqual(PL.plan_name("gemini-cli"), "Google plan")
        # Anything else by the provider's own word.
        self.assertEqual(PL.plan_name("iflow"), "iflow plan")

    def test_today_is_a_clock_and_another_day_names_it(self):
        self.assertEqual(PL.at(NOW + 12000, NOW), "05:48")
        self.assertEqual(PL.at(1787588999, NOW), "Mon 16:29")
        # A week or more away carries its date.
        self.assertEqual(PL.at(NOW + 27 * 86400, NOW), "Thu 17 Sep 02:28")

    def test_a_wait_in_hours_and_minutes(self):
        self.assertEqual(PL.until(12000), "3 h 20 min")
        self.assertEqual(PL.until(7200), "2 h")
        self.assertEqual(PL.until(2700), "45 min")
        self.assertEqual(PL.until(30), "under a minute")
        self.assertEqual(PL.until(3 * 86400 + 3600), "3 days 1 h")
        self.assertEqual(PL.until(86400 * 27), "27 days")

    def test_a_bar_says_its_share_in_cells(self):
        self.assertEqual(PL.bar(52.0, 16), "████████░░░░░░░░")
        self.assertEqual(PL.bar(0.0, 4), "░░░░")
        self.assertEqual(PL.bar(100.0, 4), "████")
        self.assertEqual(PL.bar(250.0, 4), "████")


# -- the proxy's management API, stood in ----------------------------------


class StandIn:
    """`/v0/management/auth-files` and `/v0/management/api-call` as CLIProxyAPI
    v8.1.8 answers them, in this process."""

    PASSWORD = "manage-pw"

    def __init__(self, files=(), vendor=None):
        self.files = list(files)
        self.vendor = dict(vendor or {})
        self.calls: list[dict] = []
        self.lists = 0
        outer = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _send(self, code, obj):
                data = json.dumps(obj).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def _allowed(self):
                if self.headers.get("X-Management-Key") != outer.PASSWORD:
                    self._send(401, {"error": "invalid management key"})
                    return False
                return True

            def do_GET(self):
                if not self._allowed():
                    return
                if self.path == "/v0/management/auth-files":
                    outer.lists += 1
                    return self._send(200, {"files": outer.files})
                self._send(404, {"error": "not found"})

            def do_POST(self):
                if not self._allowed():
                    return
                n = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(n) or b"{}")
                if self.path != "/v0/management/api-call":
                    return self._send(404, {"error": "not found"})
                outer.calls.append(body)
                code, hdrs, text = outer.vendor.get(
                    body.get("url"), (404, {}, "{}")
                )
                self._send(
                    200,
                    {
                        "status_code": code,
                        "header": {k: [v] for k, v in hdrs.items()},
                        "body": text,
                    },
                )

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(
            target=self.server.serve_forever, args=(0.05,), daemon=True
        ).start()

    @property
    def origin(self):
        return f"http://127.0.0.1:{self.server.server_address[1]}"

    def manager(self):
        from yvsai.core import cliproxy

        return cliproxy.Manager(self.origin, self.PASSWORD, timeout=3)

    def close(self):
        self.server.shutdown()
        self.server.server_close()


def codex_file(record=None, **kw):
    f = {
        "id": "codex-sam.json",
        "auth_index": "a1",
        "name": "codex-sam.json",
        "provider": "codex",
        "type": "codex",
        "email": "sam@example.com",
        "quota": record if record is not None else {"signals": {}},
        "id_token": {"chatgpt_account_id": "acct-42", "plan_type": "plus"},
    }
    f.update(kw)
    return f


def claude_file(record=None, **kw):
    f = {
        "id": "claude-sam.json",
        "auth_index": "b2",
        "name": "claude-sam.json",
        "provider": "claude",
        "type": "claude",
        "email": "sam@example.com",
        "quota": record if record is not None else {"signals": {}},
    }
    f.update(kw)
    return f


def google_file():
    return {
        "id": "antigravity-sam.json",
        "auth_index": "c3",
        "name": "antigravity-sam.json",
        "provider": "antigravity",
        "email": "sam@example.com",
        "quota": {"signals": {}},
    }


class _Stood(unittest.TestCase):
    def stand(self, files=(), vendor=None):
        s = StandIn(files, vendor)
        self.addCleanup(s.close)
        return s


class TheManager(_Stood):
    def test_api_call_relays_the_vendor_s_answer(self):
        s = self.stand(vendor={"https://x.test/u": (200, {"A": "1"}, "{}")})
        code, headers, body = s.manager().api_call(
            "a1",
            "GET",
            "https://x.test/u",
            {"Authorization": "Bearer $TOKEN$"},
        )
        self.assertEqual((code, body), (200, "{}"))
        self.assertEqual(headers.get("A"), "1")
        self.assertEqual(s.calls[0]["auth_index"], "a1")
        # The token is the proxy's to fill in, never this program's.
        self.assertEqual(
            s.calls[0]["header"]["Authorization"], "Bearer $TOKEN$"
        )


class TheStore(_Stood):
    def test_a_record_with_numbers_asks_nobody(self):
        s = self.stand([codex_file(CODEX_RECORD), claude_file(CLAUDE_RECORD)])
        st = PL.Limits()
        st.refresh(s.manager(), NOW)
        self.assertEqual(s.calls, [])
        plans = {p.provider: p for p in st.plans()}
        self.assertEqual(plans["codex"].source, "record")
        self.assertEqual(plans["codex"].who, "sam@example.com")
        self.assertEqual(windows(plans["claude"].windows)["5h"][0], 18.0)

    def test_an_empty_record_asks_the_vendor_once_through_the_proxy(self):
        s = self.stand(
            [codex_file()],
            vendor={PL.CODEX_USAGE: (200, {}, json.dumps(WHAM))},
        )
        st = PL.Limits()
        st.refresh(s.manager(), NOW)
        self.assertEqual(len(s.calls), 1)
        call = s.calls[0]
        self.assertEqual(call["method"], "GET")
        self.assertEqual(call["url"], PL.CODEX_USAGE)
        self.assertEqual(call["auth_index"], "a1")
        self.assertEqual(
            call["header"],
            {
                "Authorization": "Bearer $TOKEN$",
                "chatgpt-account-id": "acct-42",
                "User-Agent": "codex-cli",
            },
        )
        (plan,) = st.plans()
        self.assertEqual(plan.source, "vendor")
        self.assertEqual(windows(plan.windows)["5h"][0], 52.0)

    def test_claude_s_page_is_asked_with_its_own_headers(self):
        s = self.stand(
            [claude_file()],
            vendor={PL.CLAUDE_USAGE: (200, {}, json.dumps(OAUTH))},
        )
        st = PL.Limits()
        st.refresh(s.manager(), NOW)
        self.assertEqual(
            s.calls[0]["header"],
            {
                "Authorization": "Bearer $TOKEN$",
                "anthropic-beta": "oauth-2025-04-20",
                "Accept": "application/json",
            },
        )
        self.assertEqual(windows(st.plans()[0].windows)["wk"][0], 39.0)

    def test_none_again_within_five_minutes(self):
        s = self.stand(
            [codex_file()],
            vendor={PL.CODEX_USAGE: (200, {}, json.dumps(WHAM))},
        )
        st = PL.Limits()
        st.refresh(s.manager(), NOW)
        st.refresh(s.manager(), NOW + 60, force=True)
        st.refresh(s.manager(), NOW + PL.FLOOR - 1, force=True)
        self.assertEqual(len(s.calls), 1)
        self.assertEqual(windows(st.plans()[0].windows)["5h"][0], 52.0)
        st.refresh(s.manager(), NOW + PL.FLOOR + 1, force=True)
        self.assertEqual(len(s.calls), 2)

    def test_a_429_holds_the_next_ask_longer(self):
        s = self.stand(
            [codex_file()],
            vendor={PL.CODEX_USAGE: (429, {}, '{"detail":"slow down"}')},
        )
        st = PL.Limits()
        st.refresh(s.manager(), NOW)
        st.refresh(s.manager(), NOW + PL.FLOOR + 1, force=True)
        self.assertEqual(len(s.calls), 1)
        st.refresh(s.manager(), NOW + PL.BACKOFF + 1, force=True)
        self.assertEqual(len(s.calls), 2)
        # A second 429 doubles the hold.
        st.refresh(s.manager(), NOW + 2 * PL.BACKOFF + 2, force=True)
        self.assertEqual(len(s.calls), 2)
        st.refresh(s.manager(), NOW + 3 * PL.BACKOFF + 2, force=True)
        self.assertEqual(len(s.calls), 3)

    def test_a_vendor_s_retry_after_is_honoured(self):
        s = self.stand(
            [codex_file()],
            vendor={PL.CODEX_USAGE: (429, {"Retry-After": "3600"}, "{}")},
        )
        st = PL.Limits()
        st.refresh(s.manager(), NOW)
        st.refresh(s.manager(), NOW + PL.BACKOFF + 1, force=True)
        self.assertEqual(len(s.calls), 1)
        st.refresh(s.manager(), NOW + 3601, force=True)
        self.assertEqual(len(s.calls), 2)

    def test_a_google_plan_is_said_not_to_report(self):
        s = self.stand([google_file()])
        st = PL.Limits()
        st.refresh(s.manager(), NOW)
        self.assertEqual(s.calls, [])
        (plan,) = st.plans()
        self.assertFalse(plan.reports)
        self.assertEqual(plan.name, "Google plan")

    def test_the_record_is_read_at_most_every_half_minute(self):
        s = self.stand([codex_file(CODEX_RECORD)])
        st = PL.Limits()
        st.refresh(s.manager(), NOW)
        st.refresh(s.manager(), NOW + 5)
        self.assertEqual(s.lists, 1)
        st.refresh(s.manager(), NOW + PL.READ_EVERY + 1)
        self.assertEqual(s.lists, 2)

    def test_an_account_gone_from_the_list_is_gone(self):
        s = self.stand([codex_file(CODEX_RECORD), claude_file(CLAUDE_RECORD)])
        st = PL.Limits()
        st.refresh(s.manager(), NOW)
        s.files = [claude_file(CLAUDE_RECORD)]
        st.refresh(s.manager(), NOW + 60, force=True)
        self.assertEqual([p.provider for p in st.plans()], ["claude"])

    def test_a_proxy_that_does_not_answer_keeps_what_was_known(self):
        s = self.stand([codex_file(CODEX_RECORD)])
        st = PL.Limits()
        st.refresh(s.manager(), NOW)
        s.close()
        self.assertFalse(st.refresh(s.manager(), NOW + 60, force=True))
        self.assertEqual(len(st.plans()), 1)


# -- a spent window, said ---------------------------------------------------

COOLDOWN_RAW = json.dumps(
    {
        "error": {
            "code": "model_cooldown",
            "message": "All credentials for model gpt-5.5 are cooling down "
            "via provider codex",
            "model": "gpt-5.5",
            "reset_time": "3h20m0s",
            "reset_seconds": 12000,
            "provider": "codex",
        }
    }
)
COOLDOWN_MSG = json.loads(COOLDOWN_RAW)["error"]["message"]
CLAUDE_COOLDOWN_RAW = COOLDOWN_RAW.replace("codex", "claude").replace(
    "gpt-5.5", "claude-opus-5"
)
CLAUDE_COOLDOWN_MSG = json.loads(CLAUDE_COOLDOWN_RAW)["error"]["message"]
USAGE_RAW = json.dumps(
    {
        "error": {
            "type": "usage_limit_reached",
            "message": "The usage limit has been reached",
            "plan_type": "plus",
            "resets_at": int(NOW) + 12000,
            "resets_in_seconds": 12000,
        }
    }
)


def verdict(msg, raw, headers=None):
    from yvsai.core import apierr

    return apierr.from_http(429, msg, headers, raw=raw)


class ThePlanLimitVerdict(unittest.TestCase):
    """What the model is told is the verdict's own text, so it carries no
    vendor's name: the raw message says `via provider codex`, and it is kept
    for the trace, never for the sentence."""

    def test_a_proxy_cooldown_is_the_plan_s_window(self):
        v = verdict(COOLDOWN_MSG, COOLDOWN_RAW)
        self.assertEqual(v.kind, "cooldown")
        self.assertFalse(v.retryable)
        self.assertEqual(v.plan, "codex")
        self.assertEqual(v.reset_in, 12000)
        self.assertEqual(
            v.headline,
            "the subscription's usage window is used up; it resets in 3h20m",
        )
        self.assertEqual(v.detail, "")
        self.assertEqual(v.body, COOLDOWN_RAW)
        for word in ("codex", "Codex", "ChatGPT", "gpt"):
            self.assertNotIn(word, str(v))

    def test_with_no_number_it_says_none(self):
        raw = COOLDOWN_RAW.replace('"reset_seconds": 12000, ', "")
        v = verdict(COOLDOWN_MSG, raw)
        self.assertEqual(v.reset_in, 0)
        self.assertEqual(
            v.headline, "the subscription's usage window is used up"
        )

    def test_a_retry_after_stands_in_for_the_body_s_number(self):
        raw = COOLDOWN_RAW.replace('"reset_seconds": 12000, ', "")
        v = verdict(COOLDOWN_MSG, raw, {"Retry-After": "600"})
        self.assertEqual(v.reset_in, 600)

    def test_a_usage_limit_seen_through_the_message_alone_stops(self):
        """The client hands the classifier the message, and "The usage limit
        has been reached" matched nothing: a spent plan went back to the curve
        and was asked again for twenty minutes."""
        v = verdict("The usage limit has been reached", USAGE_RAW)
        self.assertEqual(v.kind, "cooldown")
        self.assertFalse(v.retryable)
        self.assertEqual(v.plan, "codex")
        self.assertEqual(v.reset_in, 12000)

    def test_a_plain_rate_limit_is_untouched(self):
        v = verdict("Rate limit reached: 3 requests per minute", "")
        self.assertEqual(
            (v.kind, v.plan, v.headline), ("rate", "", "rate limited")
        )

    def test_an_exhausted_quota_is_untouched(self):
        raw = (
            '{"error":{"code":"insufficient_quota","message":'
            '"You exceeded your current quota"}}'
        )
        v = verdict("You exceeded your current quota", raw)
        self.assertEqual(v.kind, "quota")
        self.assertEqual(v.plan, "")
        self.assertEqual(
            v.headline, "this account's quota or credit is exhausted"
        )

    def test_a_cooldown_that_names_no_plan_keeps_its_words(self):
        v = verdict("all credentials are cooling down", "")
        self.assertEqual(v.plan, "")
        self.assertEqual(v.headline, "the provider has this model in cooldown")
        self.assertEqual(v.detail, "all credentials are cooling down")


def store_of(*files, vendor=None, now=NOW):
    s = StandIn(files, vendor)
    try:
        st = PL.Limits()
        st.refresh(s.manager(), now)
    finally:
        s.close()
    return st


def codex_rec(p5, pwk=40, reset5=NOW + 12000, resetwk=NOW + 400000):
    return {
        "observed_at": "2026-08-21T02:28:02Z",
        "signals": {
            "X-Codex-Primary-Used-Percent": str(p5),
            "X-Codex-Primary-Window-Minutes": "300",
            "X-Codex-Primary-Reset-At": str(int(reset5)),
            "X-Codex-Secondary-Used-Percent": str(pwk),
            "X-Codex-Secondary-Window-Minutes": "10080",
            "X-Codex-Secondary-Reset-At": str(int(resetwk)),
        },
    }


class ThroughTheRealClient(unittest.TestCase):
    """The client reads the error body once and hands the classifier the
    message; the plan and the reset are in the rest of it."""

    def refused(self, raw: bytes, headers=()):
        import http.server

        from yvsai.core.apierr import ApiError
        from yvsai.core.client import ChatClient, Message

        class H(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a):
                pass

            def do_POST(self):
                self.rfile.read(int(self.headers.get("Content-Length", 0)))
                self.send_response(429)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                for k, v in headers:
                    self.send_header(k, v)
                self.end_headers()
                self.wfile.write(raw)
                self.close_connection = True

        srv = http.server.HTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=srv.handle_request, daemon=True).start()
        self.addCleanup(srv.server_close)
        c = ChatClient(f"http://127.0.0.1:{srv.server_port}/v1")
        with self.assertRaises(ApiError) as cm:
            c.stream_chat([Message("user", "hi")], {"_model_id": "m"})
        return cm.exception

    def test_the_proxy_s_cooldown_arrives_as_the_plan_s(self):
        e = self.refused(COOLDOWN_RAW.encode())
        self.assertEqual(e.verdict.plan, "codex")
        self.assertEqual(e.verdict.reset_in, 12000)
        self.assertFalse(e.verdict.retryable)
        self.assertEqual(e.verdict.body, COOLDOWN_RAW)
        # What every model that hears of it reads.
        self.assertNotIn("codex", str(e))
        self.assertIn("3h20m", str(e))

    def test_a_spent_chatgpt_plan_stops_at_once(self):
        e = self.refused(USAGE_RAW.encode())
        self.assertEqual(e.verdict.kind, "cooldown")
        self.assertEqual(e.verdict.plan, "codex")


class ThePersonIsTold(_UTC):
    def test_codex_with_its_record(self):
        st = store_of(codex_file(codex_rec(100)))
        said = PL.said(verdict(COOLDOWN_MSG, COOLDOWN_RAW), NOW, st.plans())
        self.assertEqual(
            said,
            "Your ChatGPT plan's 5-hour limit is used up.\n"
            "It resets at 05:48, in 3 h 20 min.\n"
            "/model to keep going on another model or provider.",
        )

    def test_codex_without_a_record_says_its_usage_limit(self):
        said = PL.said(verdict(COOLDOWN_MSG, COOLDOWN_RAW), NOW, [])
        self.assertEqual(
            said.splitlines()[0], "Your ChatGPT plan's usage limit is used up."
        )
        self.assertEqual(
            said.splitlines()[1], "It resets at 05:48, in 3 h 20 min."
        )

    def test_claude_s_week(self):
        rec = json.loads(json.dumps(CLAUDE_RECORD))
        rec["signals"]["Anthropic-Ratelimit-Unified-7d-Status"] = "rejected"
        rec["signals"]["Anthropic-Ratelimit-Unified-7d-Utilization"] = "1.0"
        st = store_of(claude_file(rec))
        v = verdict(
            CLAUDE_COOLDOWN_MSG,
            CLAUDE_COOLDOWN_RAW.replace('"reset_seconds": 12000, ', ""),
        )
        said = PL.said(v, NOW, st.plans())
        # No number in the refusal: the window's own reset is the time.
        self.assertEqual(
            said.splitlines()[:2],
            [
                "Your Claude plan's weekly limit is used up.",
                "It resets at Tue 22:00, in 4 days 19 h.",
            ],
        )

    def test_a_record_that_lags_is_matched_by_its_reset(self):
        st = store_of(codex_file(codex_rec(82, 71)))
        said = PL.said(verdict(COOLDOWN_MSG, COOLDOWN_RAW), NOW, st.plans())
        self.assertEqual(
            said.splitlines()[0],
            "Your ChatGPT plan's 5-hour limit is used up.",
        )
        # A reset that matches no window names none.
        far = COOLDOWN_RAW.replace(
            '"reset_seconds": 12000', '"reset_seconds": 900'
        )
        said = PL.said(verdict(COOLDOWN_MSG, far), NOW, st.plans())
        self.assertEqual(
            said.splitlines()[0],
            "Your ChatGPT plan's usage limit is used up.",
        )

    def test_with_no_time_anywhere_it_says_so(self):
        raw = COOLDOWN_RAW.replace('"reset_seconds": 12000, ', "")
        said = PL.said(verdict(COOLDOWN_MSG, raw), NOW, [])
        self.assertEqual(
            said.splitlines()[1], "It did not say when it resets."
        )

    def test_anything_else_is_not_a_plan_s(self):
        for v in (
            verdict("Rate limit reached: 3 requests per minute", ""),
            verdict("all credentials are cooling down", ""),
            verdict("You exceeded your current quota", ""),
        ):
            self.assertIsNone(PL.said(v, NOW, []))
        self.assertIsNone(PL.said(None, NOW, []))


# -- the warning rows, the bar's field, and when it is all read ----------


class TheWarnings(_UTC):
    def refreshed(self, st, rec, now=NOW):
        s = StandIn([codex_file(rec)])
        try:
            st.refresh(s.manager(), now, force=True)
        finally:
            s.close()
        return st.warnings(now)

    def test_eighty_then_ninety_five_once_each(self):
        st = PL.Limits()
        self.assertEqual(self.refreshed(st, codex_rec(79)), [])
        self.assertEqual(
            self.refreshed(st, codex_rec(82)),
            [("ChatGPT plan · 5-hour 82% used", "resets 05:48")],
        )
        self.assertEqual(self.refreshed(st, codex_rec(88)), [])
        self.assertEqual(
            self.refreshed(st, codex_rec(96)),
            [("ChatGPT plan · 5-hour 96% used", "resets 05:48")],
        )
        self.assertEqual(self.refreshed(st, codex_rec(99)), [])

    def test_a_jump_past_both_says_the_higher_once(self):
        st = PL.Limits()
        self.assertEqual(len(self.refreshed(st, codex_rec(97))), 1)
        self.assertEqual(self.refreshed(st, codex_rec(97)), [])

    def test_a_new_window_is_said_again(self):
        st = PL.Limits()
        self.assertEqual(len(self.refreshed(st, codex_rec(85))), 1)
        later = NOW + 6 * 3600
        rec = codex_rec(84, reset5=later + 12000)
        self.assertEqual(len(self.refreshed(st, rec, later)), 1)

    def test_a_reset_read_a_second_apart_is_the_same_window(self):
        st = PL.Limits()
        self.assertEqual(len(self.refreshed(st, codex_rec(85))), 1)
        rec = codex_rec(86, reset5=NOW + 12001)
        self.assertEqual(self.refreshed(st, rec), [])

    def test_the_week_has_its_own(self):
        st = PL.Limits()
        got = self.refreshed(st, codex_rec(10, pwk=81))
        self.assertEqual(
            got, [("ChatGPT plan · Weekly 81% used", "resets Tue 17:34")]
        )


class TheBarsField(unittest.TestCase):
    def test_five_hours_then_the_week(self):
        st = store_of(codex_file(codex_rec(52, pwk=71)))
        self.assertEqual(st.status("codex"), ("5h 52% · wk 71%", 71.0))

    def test_what_is_not_known_is_left_out(self):
        rec = codex_rec(52)
        for k in list(rec["signals"]):
            if k.startswith("X-Codex-Secondary"):
                del rec["signals"][k]
        st = store_of(codex_file(rec))
        self.assertEqual(st.status("codex"), ("5h 52%", 52.0))

    def test_a_plan_nobody_signed_in_to_is_nothing(self):
        st = store_of(codex_file(codex_rec(52)))
        self.assertEqual(st.status("claude"), ("", 0.0))
        self.assertEqual(PL.Limits().status("codex"), ("", 0.0))


class _Remote:
    def __init__(self, model, owner=None, managed=True):
        from yvsai.core import cliproxy

        self.model = model
        self.base_url = cliproxy.base_url() if managed else "http://x/v1"
        self.info = {model: {"owner": owner}} if owner else {}


class TheAccountInUse(unittest.TestCase):
    def test_by_the_model_s_owner(self):
        self.assertEqual(PL.in_use(_Remote("gpt-5.5", "openai")), "codex")
        self.assertEqual(
            PL.in_use(_Remote("claude-opus-5", "anthropic")), "claude"
        )

    def test_by_its_name_where_no_owner_is_listed(self):
        self.assertEqual(PL.in_use(_Remote("claude-sonnet-5")), "claude")
        self.assertEqual(PL.in_use(_Remote("gpt-5.3-codex")), "codex")
        self.assertEqual(PL.in_use(_Remote("gemini-3-pro")), "")

    def test_only_the_built_in_subscription(self):
        """Its records are the only ones this program can read."""
        self.assertEqual(
            PL.in_use(_Remote("gpt-5.5", "openai", managed=False)), ""
        )
        self.assertEqual(PL.in_use(None), "")


class TheGate(unittest.TestCase):
    """The management password goes only to the proxy this program installed
    and runs, the subscription dialog's rule: nothing is started, no key is
    made, and a squatter on its port is asked nothing."""

    def gate(self, installed=True, listeners=(1,), holder="", pw="pw"):
        from unittest import mock

        from yvsai.backend import providers as prov
        from yvsai.core import cliproxy as cp

        made = []
        with (
            mock.patch.object(
                cp, "installed", lambda: object() if installed else None
            ),
            mock.patch.object(cp, "_listeners", lambda port: listeners),
            mock.patch.object(cp, "check_holder", lambda *a: holder),
            mock.patch.object(prov.secrets, "get", lambda k: pw),
            mock.patch.object(prov.secrets, "set", lambda *a: made.append(a)),
        ):
            got = PL.managed()
        self.assertEqual(made, [])
        return got

    def test_the_installed_proxy_holding_its_port(self):
        m = self.gate()
        self.assertEqual(m.password, "pw")

    def test_it_waits_as_long_as_a_vendor_s_page_takes(self):
        # A usage page is asked through the proxy, a round trip to the
        # vendor
        self.assertGreaterEqual(self.gate().timeout, PL.ASK_WAIT)
        self.assertGreaterEqual(PL.ASK_WAIT, 10)

    def test_anything_less_is_nobody_asked(self):
        self.assertIsNone(self.gate(installed=False))
        self.assertIsNone(self.gate(listeners=()))
        self.assertIsNone(self.gate(listeners=None))
        self.assertIsNone(self.gate(holder="another user holds it"))
        self.assertIsNone(self.gate(pw=""))


class TheKick(_Stood):
    def test_it_reads_on_a_thread_and_says_when_done(self):
        now = time.time()
        rec = codex_rec(90, reset5=now + 3600, resetwk=now + 86400)
        s = self.stand([codex_file(rec)])
        st = PL.Limits()
        done = threading.Event()
        seen = []

        def then():
            seen.append(threading.current_thread().name)
            done.set()

        t = PL.kick(st, then=then, get=s.manager)
        self.assertTrue(done.wait(5))
        t.join(5)
        self.assertEqual(seen, ["plan-limits"])
        self.assertEqual(st.status("codex")[0], "5h 90% · wk 40%")

    def test_nobody_to_ask_reads_nothing_and_still_says_so(self):
        st = PL.Limits()
        done = threading.Event()
        PL.kick(st, then=done.set, get=lambda: None).join(5)
        self.assertTrue(done.is_set())
        self.assertEqual(st.plans(), [])


if __name__ == "__main__":
    unittest.main()
