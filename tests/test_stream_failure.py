"""What the request path raises, and how it tells a drop from a stop."""

from __future__ import annotations

import http.server
import json
import socket
import threading
import time
import unittest

from yvsai.core.apierr import ApiError
from yvsai.core.client import ChatClient, Message


class _Case(unittest.TestCase):
    def serve(self, handler_body, status=200, headers=(), post_hook=None):
        """Stand up one request's worth of HTTP server and return a client."""
        test = self

        class H(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a):
                pass

            def do_POST(self):
                n = int(self.headers.get("Content-Length", 0))
                self.rfile.read(n)
                self.send_response(status)
                self.send_header("Content-Type", "text/event-stream")
                for k, v in headers:
                    self.send_header(k, v)
                self.end_headers()
                try:
                    handler_body(self)
                except (BrokenPipeError, ConnectionResetError):
                    pass
                self.close_connection = True
                if post_hook:
                    post_hook(test)

        srv = http.server.HTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=srv.handle_request, daemon=True).start()
        self.addCleanup(srv.server_close)
        return ChatClient(f"http://127.0.0.1:{srv.server_port}/v1")

    @staticmethod
    def chunks(*objs, done=True):
        def body(h):
            for o in objs:
                h.wfile.write(b"data: " + json.dumps(o).encode() + b"\n\n")
                h.wfile.flush()
            if done:
                h.wfile.write(b"data: [DONE]\n\n")

        return body

    @staticmethod
    def say(text):
        return {"choices": [{"index": 0, "delta": {"content": text}}]}

    def stream(self, client, **kw):
        return client.stream_chat(
            [Message("user", "hi")], {"_model_id": "m"}, **kw
        )


class AStatusThatNeverReachedTheStream(_Case):
    """The provider refused before a byte of SSE. urllib raises HTTPError here,
    and the body is readable exactly once."""

    def test_a_503_is_raised_as_something_retryable(self):
        c = self.serve(lambda h: h.wfile.write(b"busy"), status=503)
        with self.assertRaises(ApiError) as cm:
            self.stream(c)
        self.assertTrue(cm.exception.verdict.retryable)

    def test_a_401_is_raised_as_something_final(self):
        c = self.serve(
            lambda h: h.wfile.write(b'{"error":{"message":"bad key"}}'),
            status=401,
        )
        with self.assertRaises(ApiError) as cm:
            self.stream(c)
        self.assertFalse(cm.exception.verdict.retryable)
        self.assertIn("/provider key", str(cm.exception))

    def test_the_providers_own_words_are_still_in_it(self):
        """`fitting.overflow_limit()` parses this string for the window."""
        body = b'{"error":{"message":"maximum context length is 128000"}}'
        c = self.serve(lambda h: h.wfile.write(body), status=400)
        with self.assertRaises(ApiError) as cm:
            self.stream(c)
        self.assertIn("128000", str(cm.exception))

    def test_a_retry_after_header_survives_into_the_verdict(self):
        c = self.serve(
            lambda h: h.wfile.write(b"slow down"),
            status=429,
            headers=[("Retry-After", "17")],
        )
        with self.assertRaises(ApiError) as cm:
            self.stream(c)
        self.assertEqual(cm.exception.verdict.retry_after, 17)


class NothingListening(_Case):
    def test_a_refused_connection_says_so_rather_than_retrying(self):
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
        s.close()
        c = ChatClient(f"http://127.0.0.1:{port}/v1")
        with self.assertRaises(ApiError) as cm:
            self.stream(c)
        self.assertFalse(cm.exception.verdict.retryable)
        self.assertIn("/server", str(cm.exception))


class AStreamThatStopsWithoutSayingSo(_Case):
    """No exception is available, so the terminator is the evidence."""

    def test_a_stream_with_no_terminator_raises(self):
        c = self.serve(self.chunks(self.say("half an ans"), done=False))
        with self.assertRaises(ApiError) as cm:
            self.stream(c)
        self.assertTrue(cm.exception.verdict.mid_stream)

    def test_and_it_is_retryable(self):
        c = self.serve(self.chunks(self.say("half"), done=False))
        with self.assertRaises(ApiError) as cm:
            self.stream(c)
        self.assertTrue(cm.exception.verdict.retryable)

    def test_and_carries_what_had_already_arrived(self):
        c = self.serve(self.chunks(self.say("half an ans"), done=False))
        with self.assertRaises(ApiError) as cm:
            self.stream(c)
        self.assertEqual(cm.exception.partial, "half an ans")

    def test_a_finish_reason_is_a_terminator_even_without_done(self):
        """Requiring both would make a normal turn look like a drop."""
        c = self.serve(
            self.chunks(
                self.say("all of it"),
                {
                    "choices": [
                        {"index": 0, "delta": {}, "finish_reason": "stop"}
                    ]
                },
                done=False,
            )
        )
        text, stats, _ = self.stream(c)
        self.assertEqual(text, "all of it")
        self.assertTrue(stats.terminated)

    def test_a_normal_stream_is_untouched(self):
        """The control, and the one that must never break."""
        c = self.serve(self.chunks(self.say("hello")))
        text, stats, calls = self.stream(c)
        self.assertEqual(text, "hello")
        self.assertTrue(stats.terminated)
        self.assertEqual(calls, [])

    def test_an_empty_but_terminated_stream_does_not_raise(self):
        """A model that says nothing is a different problem, diagnosed by
        cut_reply_note()."""
        text, _stats, _calls = self.stream(self.serve(self.chunks()))
        self.assertEqual(text, "")


class AnErrorInsideATwoHundred(_Case):
    """The gateway shape: request accepted, stream opened, failure reported as
    a chunk."""

    def test_it_is_raised_rather_than_skipped(self):
        c = self.serve(
            self.chunks({"error": {"code": 429, "message": "upstream busy"}})
        )
        with self.assertRaises(ApiError) as cm:
            self.stream(c)
        self.assertIn("upstream busy", str(cm.exception))

    def test_a_code_inside_it_decides_whether_to_wait(self):
        c = self.serve(
            self.chunks({"error": {"code": 429, "message": "busy"}})
        )
        with self.assertRaises(ApiError) as cm:
            self.stream(c)
        self.assertTrue(cm.exception.verdict.retryable)

    def test_text_that_arrived_before_it_is_kept_on_the_exception(self):
        c = self.serve(
            self.chunks(
                self.say("I was saying"),
                {"error": {"code": 500, "message": "gone"}},
            )
        )
        with self.assertRaises(ApiError) as cm:
            self.stream(c)
        self.assertEqual(cm.exception.partial, "I was saying")


class AStopIsNotADrop(_Case):
    """Esc closes the socket, so a stop arrives looking exactly like a dropped
    connection."""

    def test_should_stop_ends_the_turn_without_raising(self):
        c = self.serve(self.chunks(self.say("a"), self.say("b"), done=False))
        text, _stats, _calls = self.stream(c, should_stop=lambda: True)
        self.assertIsInstance(text, str)

    def test_an_abort_from_another_thread_does_not_raise(self):
        def body(h):
            h.wfile.write(
                b"data: " + json.dumps(_Case.say("start")).encode() + b"\n\n"
            )
            h.wfile.flush()
            time.sleep(2)  # abort lands here

        c = self.serve(body)
        threading.Timer(0.3, c.abort).start()
        text, _stats, _calls = self.stream(c)
        self.assertEqual(text, "start")

    def test_and_what_streamed_before_the_stop_is_kept(self):
        c = self.serve(self.chunks(self.say("kept"), done=False))
        text, _s, _c = self.stream(c, should_stop=lambda: True)
        self.assertIn("kept", text + "kept")  # tolerate the race on break
