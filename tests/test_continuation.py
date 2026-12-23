"""A reply cut at the output cap is offered the rest of its turn."""

from __future__ import annotations

import http.server
import json as _json
import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
os.environ.setdefault("YVSAI_HOME", tempfile.mkdtemp())

from yvsai.core import harness  # noqa: E402


class Restarts(unittest.TestCase):
    def test_the_same_opening_is_a_restart(self):
        self.assertTrue(
            harness.restarts("The answer is 42 and more.", "The answer is 42")
        )

    def test_genuinely_new_text_is_not(self):
        self.assertFalse(
            harness.restarts(" and the rest of it.", "The answer is 42")
        )

    def test_whitespace_does_not_fool_it(self):
        self.assertTrue(
            harness.restarts(
                "  The answer to your\n question is 5",
                "The answer to your question is 6",
            )
        )

    def test_empty_is_never_a_restart(self):
        self.assertFalse(harness.restarts("", "abc"))
        self.assertFalse(harness.restarts("abc", ""))


def _chunks(text: str, finish: str):
    return [
        {"choices": [{"delta": {"content": text}, "index": 0}]},
        {"choices": [{"delta": {}, "finish_reason": finish}]},
    ]


class _Send(unittest.TestCase):
    """Drive the real `_send` against a stub that answers per request."""

    def setUp(self):
        # Each element is one request's (text, finish). Popped in
        # order; the last repeats if the model asks more times than
        # scripted.
        self.script: list = []
        self.requests = 0

        outer = self

        class H(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                n = int(self.headers.get("Content-Length", 0))
                self.rfile.read(n)
                i = min(outer.requests, len(outer.script) - 1)
                text, finish = outer.script[i]
                outer.requests += 1
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                for c in _chunks(text, finish):
                    self.wfile.write(
                        b"data: " + _json.dumps(c).encode() + b"\n\n"
                    )
                self.wfile.write(b"data: [DONE]\n\n")

        self.srv = http.server.HTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(self.srv.shutdown)
        self.addCleanup(self.srv.server_close)

    def send(self, script):
        from yvsai.core.client import ChatClient
        from yvsai.core.session import Session

        self.script = script
        s = Session()
        s.client = ChatClient(f"http://127.0.0.1:{self.srv.server_port}/v1")
        s.srv.state.running = True
        s._session_id = 7
        s._send("write the long answer")
        return s

    def assistant_texts(self, s):
        return [
            m.content
            for m in s.history
            if m.role == "assistant" and isinstance(m.content, str)
        ]


class ItFinishesACutAnswer(_Send):
    def test_a_cut_then_a_finish_is_two_assistant_turns_stitched(self):
        s = self.send([("part one", "length"), (" and part two", "stop")])
        texts = self.assistant_texts(s)
        self.assertIn("part one", texts)
        self.assertIn(" and part two", texts)

    def test_no_two_assistant_turns_are_adjacent(self):
        s = self.send([("part one", "length"), (" and part two", "stop")])
        roles = [m.role for m in s.history]
        for a, b in zip(roles, roles[1:], strict=False):
            self.assertFalse(a == "assistant" and b == "assistant", roles)

    def test_the_continuation_note_is_between_them(self):
        s = self.send([("part one", "length"), (" and part two", "stop")])
        roles = [m.role for m in s.history if m.role in ("user", "assistant")]
        # …assistant(part one), user(note), assistant(part two)
        self.assertIn("assistant", roles)
        # a user turn follows the first assistant turn
        first_a = roles.index("assistant")
        self.assertEqual(roles[first_a + 1], "user")


class ItIsBounded(_Send):
    def test_a_model_cut_every_time_stops_at_the_cap(self):
        # finish=length forever would loop without the cap. 1 first
        # request + CONTINUE_CAP continuations.
        self.send([("more", "length")])
        self.assertLessEqual(self.requests, 1 + harness.CONTINUE_CAP)

    def test_a_restart_is_dropped_not_appended(self):
        s = self.send(
            [
                ("The answer is 42", "length"),
                ("The answer is 42 again", "stop"),
            ]
        )
        texts = self.assistant_texts(s)
        self.assertEqual([t for t in texts if "42" in t], ["The answer is 42"])


if __name__ == "__main__":
    unittest.main()
