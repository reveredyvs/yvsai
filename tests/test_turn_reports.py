"""Through `telemetry.failure` with a fixed cause, so consent, once a day per
signature and the 50 cap hold, and nothing the model or the provider wrote is
in it. Only what may be this program's or its provider path's.
"""

from __future__ import annotations

import json
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

from tests.test_cut_empty import CUT, THOUGHT, _end, _thinks, _Turn, _usage


class _Recorded(_Turn):
    def setUp(self):
        super().setUp()
        from yvsai.core import telemetry

        self.reported: list = []

        def failure(kind, exc=None, detail="", **kw):
            self.reported.append((kind, kw.get("cause"), exc))
            return True

        p = mock.patch.object(telemetry, "failure", failure)
        p.start()
        self.addCleanup(p.stop)


class ATurnThatEndedWithNothing(_Recorded):
    def test_cut_twice_is_reported_with_its_outcome_and_finish(self):
        self.run_turn({"first": CUT(), "cut_empty": CUT()})
        self.assertEqual(
            self.reported,
            [("turn:empty", "cut_empty finish=length twice", None)],
        )

    def test_thought_only_twice(self):
        self.run_turn({"first": THOUGHT, "thought_only": THOUGHT})
        self.assertEqual(
            self.reported,
            [("turn:empty", "thought_only finish=stop twice", None)],
        )

    def test_a_finish_nobody_listed_is_other(self):
        weird = _thinks("x\n") + [_end("Weird Reason!", _usage(40, 30))]
        self.run_turn({"first": weird, "thought_only": weird})
        self.assertEqual(
            self.reported,
            [("turn:empty", "thought_only finish=other twice", None)],
        )

    def test_a_vendors_refusal_is_not_reported(self):
        first = _thinks("x\n") + [_end("content_filter", _usage(40, 30))]
        self.run_turn({"first": first})
        self.assertEqual(self.reported, [])

    def test_a_retry_that_answered_is_not_a_failure(self):
        self.run_turn({"first": CUT()})  # the re-ask answers "four"
        self.assertEqual(self.reported, [])


_SECRET_WORDS = "invalid api key sk-secret-words"


def _refusing(status: int, words: str = _SECRET_WORDS):
    class _H(BaseHTTPRequestHandler):
        def do_POST(self):  # noqa: N802
            self.rfile.read(int(self.headers.get("Content-Length", 0)))
            body = json.dumps({"error": {"message": words}}).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            """Silence."""

    return _H


class AProviderErrorThePersonSaw(_Recorded):
    def turn_against(
        self, status: int, stop: bool = False, words: str = _SECRET_WORDS
    ):
        from yvsai.core.client import ChatClient
        from yvsai.core.session import Session

        srv = ThreadingHTTPServer(("127.0.0.1", 0), _refusing(status, words))
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        s = Session()
        s.client = ChatClient(f"http://127.0.0.1:{srv.server_address[1]}/v1")
        s.srv.state.running = True
        if stop:
            s._interrupt.set()
        s._send("hello")
        return s

    def test_a_bad_request_is_its_kind_and_status_class(self):
        self.turn_against(400)
        kinds = [(k, c) for k, c, _e in self.reported]
        self.assertEqual(kinds, [("provider:bad_request", "status 4xx")])
        # The provider's words reach no field of the report.
        self.assertNotIn("sk-secret", repr(self.reported))

    def test_a_missing_model(self):
        self.turn_against(404)
        kinds = [(k, c) for k, c, _e in self.reported]
        self.assertEqual(kinds, [("provider:not_found", "status 4xx")])

    def test_a_refused_key_is_the_persons_and_not_reported(self):
        self.turn_against(401)
        self.assertEqual(self.reported, [])

    def test_a_conversation_too_long_for_the_window_is_not_reported(self):
        words = (
            "This model's maximum context length is 8192 tokens. However, "
            "you requested 9000 tokens. Please reduce the length."
        )
        from yvsai.core import fitting

        self.assertEqual(fitting.overflow_limit(words), 8192)
        with mock.patch(
            "yvsai.core.session.Session._offer_move", lambda *a, **k: False
        ):
            self.turn_against(400, words=words)
        self.assertEqual(
            [k for k, _c, _e in self.reported if k.startswith("provider:")],
            [],
        )

    def test_a_stop_is_not_a_provider_failure(self):
        self.turn_against(400, stop=True)
        self.assertEqual(
            [k for k, _c, _e in self.reported if k.startswith("provider:")],
            [],
        )


if __name__ == "__main__":
    unittest.main()
