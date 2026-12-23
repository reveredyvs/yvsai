"""The retry as it actually runs: a real turn against a real socket."""

from __future__ import annotations

import http.server
import json
import threading
import unittest

from yvsai import app as app_mod
from yvsai.core import apierr as apierr_mod
from yvsai.core.apierr import ApiError
from yvsai.core.client import ChatClient, Message
from yvsai.ui import render as R
from yvsai.ui import adapters
from yvsai.ui.screen import Transcript
from yvsai.ui.theme import SKINS


def sse(*objs, done=True):
    out = b""
    for o in objs:
        out += b"data: " + json.dumps(o).encode() + b"\n\n"
    return out + (b"data: [DONE]\n\n" if done else b"")


def says(text):
    return {"choices": [{"index": 0, "delta": {"content": text}}]}


def stops():
    return {"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]}


class ARealTurn(unittest.TestCase):
    """A Repl with only the fields `_turn` reads."""

    def setUp(self):
        self.plan = []  # one entry per request: (status, body_bytes)
        self.served = []
        self.transcript = Transcript()
        R.set_sink(self.transcript)
        R.set_transcript(self.transcript)
        self.addCleanup(R.set_sink, None)
        self.addCleanup(R.set_transcript, None)
        # No waiting in a test. The curve is proved in test_retry.py;
        # here only the wiring matters, and a real 60s wait would prove
        # it slowly.
        self.slept = []
        self.repl = self._repl()

    def _repl(self):
        r = object.__new__(app_mod.Repl)
        r.theme = SKINS["fool"]  # `t` is a read-only property over this
        r.transcript = self.transcript
        r.view = adapters.TranscriptView(self.transcript)
        r._interrupt = threading.Event()
        r._activity = None
        r._stream_writer = None
        r.settings = {"_model_id": "m", "max_tokens": -1}
        # The cache high-water mark _turn keeps, for over_window().
        r._max_cached = 0
        r._cache_pinned = 0
        r.remote = None
        r.ctx_pct = lambda: 5
        r._paint_thinking = lambda *a, **k: None
        r.client = ChatClient(f"http://127.0.0.1:{self._serve()}/v1")
        return r

    def _serve(self):
        # Read through the test instance, not a captured list.
        test = self

        class H(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a):
                pass

            def do_POST(self):
                n = int(self.headers.get("Content-Length", 0))
                self.rfile.read(n)
                i = len(test.served)
                test.served.append(i)
                plan = test.plan
                status, body = (
                    plan[i]
                    if i < len(plan)
                    else (200, sse(says("."), stops()))
                )
                self.send_response(status)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(
            target=srv.serve_forever,
            kwargs={"poll_interval": 0.02},
            daemon=True,
        ).start()
        self.addCleanup(srv.shutdown)
        self.addCleanup(srv.server_close)
        return srv.server_port

    def turn(self):
        """Run one turn with the waiting stubbed out."""
        real = apierr_mod.delay_for
        apierr_mod.delay_for = lambda *a, **k: 0
        self.addCleanup(setattr, apierr_mod, "delay_for", real)
        return self.repl._turn([Message("user", "hi")], [], show_stats=False)

    def shown(self):
        return "".join(txt for _s, txt in self.transcript.formatted())


class AProviderThatComesBack(ARealTurn):
    def test_the_answer_arrives_after_a_503(self):
        self.plan = [(503, b"busy"), (200, sse(says("the answer"), stops()))]
        text, _stats, _calls = self.turn()
        self.assertEqual(text, "the answer")

    def test_and_it_really_did_take_two_requests(self):
        self.plan = [(503, b"busy"), (200, sse(says("ok"), stops()))]
        self.turn()
        self.assertEqual(len(self.served), 2)

    def test_the_transcript_holds_the_answer_exactly_once(self):
        self.plan = [
            (200, sse(says("partial reply\n"), done=False)),
            (200, sse(says("partial reply\nand the rest\n"), stops())),
        ]
        self.turn()
        self.assertEqual(self.shown().count("partial reply"), 1)

    def test_a_recovered_turn_leaves_a_line_saying_so(self):
        self.plan = [(503, b"busy"), (200, sse(says("ok"), stops()))]
        self.turn()
        self.assertIn("recovered", self.shown())

    def test_an_ordinary_turn_leaves_no_such_line(self):
        """The control."""
        self.plan = [(200, sse(says("fine"), stops()))]
        self.turn()
        self.assertNotIn("recovered", self.shown())


class AProviderThatDoesNot(ARealTurn):
    def test_a_rejected_key_raises_at_once(self):
        self.plan = [(401, b'{"error":{"message":"bad key"}}')] * 4
        with self.assertRaises(ApiError):
            self.turn()
        self.assertEqual(len(self.served), 1)

    def test_a_stream_that_keeps_dropping_gives_up_after_three(self):
        self.plan = [(200, sse(says("half"), done=False))] * 6
        self.turn()
        self.assertEqual(len(self.served), 3)

    def test_and_keeps_what_arrived_rather_than_raising(self):
        """The screen already has it so raising would leave an answer visible
        that the model never receives back."""
        self.plan = [(200, sse(says("all I got"), done=False))] * 6
        text, stats, _calls = self.turn()
        self.assertEqual(text, "all I got")
        self.assertEqual(stats.finish, "incomplete")

    def test_and_says_the_reply_is_incomplete(self):
        self.plan = [(200, sse(says("all I got"), done=False))] * 6
        self.turn()
        self.assertIn("incomplete", self.shown())


class WhatTheSecondAttemptLooksLike(ARealTurn):
    """The reassignments."""

    def test_a_code_fence_left_open_by_the_first_attempt_is_gone(self):
        self.plan = [
            (200, sse(says("here:\n```python\nx = "), done=False)),
            (200, sse(says("a plain answer"), stops())),
        ]
        text, _s, _c = self.turn()
        self.assertEqual(text, "a plain answer")
        self.assertNotIn("x = ", self.shown())

    def test_the_answer_glyph_comes_back_for_the_second_attempt(self):
        """`opened[0]` gates it, and a retry that forgets to reset it prints
        the reply with no marker at all."""
        self.plan = [
            (200, sse(says("first\n"), done=False)),
            (200, sse(says("second\n"), stops())),
        ]
        self.turn()
        shown = self.shown()
        self.assertIn("second", shown)
        self.assertEqual(shown.count("▎"), 1)


class TheReasoningFromADiscardedAttempt(ARealTurn):
    """`think["mark"]` is an absolute row index and `fold_thinking()` writes
    through it."""

    @staticmethod
    def thinks(text):
        return {
            "choices": [{"index": 0, "delta": {"reasoning_content": text}}]
        }

    def plan_two_thoughts(self):
        """The first attempt drops *while still thinking*."""
        return [
            (200, sse(self.thinks("first thought\n"), done=False)),
            (
                200,
                sse(self.thinks("second thought\n"), says("b\n"), stops()),
            ),
        ]

    def test_only_the_surviving_attempts_thinking_is_folded(self):
        self.plan = self.plan_two_thoughts()
        self.turn()
        blocks = [b for b in self.transcript.blocks.values()]
        text = "\n".join("\n".join(b.lines) for b in blocks)
        self.assertNotIn("first thought", text)

    def test_and_there_is_one_thinking_block_not_two(self):
        self.plan = self.plan_two_thoughts()
        self.turn()
        kinds = [b.kind for b in self.transcript.blocks.values()]
        self.assertEqual(kinds.count("reasoning"), 1)


class AStopDuringTheWait(ARealTurn):
    def test_it_does_not_try_again(self):
        self.plan = [(503, b"busy")] * 5
        self.repl._interrupt.set()
        with self.assertRaises(ApiError):
            self.turn()
        self.assertEqual(len(self.served), 1)
