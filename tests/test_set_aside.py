"""An answer the program asked again about folds into one row."""

from __future__ import annotations

import json
import os
import re
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from yvsai.ui import render, theme

ANSI = re.compile(r"\x1b\[[0-9;]*m")


class _Screen(unittest.TestCase):
    def setUp(self):
        from prompt_toolkit.application import create_app_session
        from prompt_toolkit.input import create_pipe_input
        from prompt_toolkit.output import DummyOutput

        from yvsai.ui.screen import Transcript

        pipe = self.enterContext(create_pipe_input())
        self.enterContext(create_app_session(input=pipe, output=DummyOutput()))
        self.t = theme.get(theme.DEFAULT)
        self.tr = Transcript()
        self.cols = 100
        prev = (render._width_hook, render._sink, render._transcript)
        self.addCleanup(render.set_transcript, prev[2])
        self.addCleanup(render.set_sink, prev[1])
        self.addCleanup(render.set_width_hook, prev[0])
        self.addCleanup(setattr, render, "_console", render._console)
        render._console = None
        render.set_width_hook(lambda: self.cols)
        render.set_sink(self.tr)
        render.set_transcript(self.tr)
        render.end_batch()
        self.addCleanup(render.end_batch)
        for name in ("_live", "_answer_at", "_answer_cuts", "_prev_group"):
            self.addCleanup(setattr, render, name, getattr(render, name))
        render._prev_group = None

    def screen(self) -> list[str]:
        with self.tr._lock:
            rows = self.tr._rows(0, len(self.tr.lines))
        return [ANSI.sub("", r) for r in "\n".join(rows).split("\n")]

    def answer(self, text: str) -> None:
        render.assistant_open(self.t)
        render.console().print(text)


class TheFold(_Screen):
    def asked_again(self, why="the edit was not checked"):
        """What `_renudge` does: the answer, the `asked again` line, the next
        answer under it; the fold opens to the answer alone."""
        self.answer("All done, the fog rule is fixed.")
        start = render.answer_mark()
        self.body_end = render.here()
        render.info(f"↺ {why} — asked again", self.t)
        end = render.here()
        self.answer("Not done: I ran no test. Running it now.")
        return start, end

    def test_the_first_answer_is_one_row_and_the_second_stands(self):
        start, end = self.asked_again()
        self.assertTrue(
            render.set_aside(start, end, "the edit was not checked", self.t)
        )
        rows = self.screen()
        text = "\n".join(rows)
        self.assertNotIn("All done", text)
        self.assertNotIn("asked again", text)
        self.assertIn("Not done: I ran no test.", text)
        (row,) = [r for r in rows if "↺" in r]
        self.assertIn(
            "The first answer, set aside: the edit was not checked", row
        )
        self.assertTrue(row.rstrip().endswith("⋯"), row)
        self.assertEqual(render.visible_len(row), render.width())

    def test_the_answer_is_behind_the_fold(self):
        start, end = self.asked_again()
        render.set_aside(
            start, end, "the edit was not checked", self.t, self.body_end
        )
        (blk,) = [b for b in self.tr.blocks.values() if b.kind == "aside"]
        self.tr.toggle(blk)
        text = "\n".join(self.screen())
        self.assertIn("All done, the fog rule is fixed.", text)
        self.assertNotIn("asked again", text)

    def test_nothing_below_moves(self):
        start, end = self.asked_again()
        n = len(self.tr.lines)
        render.set_aside(start, end, "x", self.t)
        self.assertEqual(len(self.tr.lines), n)

    def test_the_row_is_drawn_again_at_a_new_width(self):
        start, end = self.asked_again()
        render.set_aside(start, end, "the edit was not checked", self.t)
        self.cols = 64
        render.resized()
        self.tr.rebake(
            render.width(),
            lambda row, w: render.rebake_row(row, self.t, w),
            lambda src, w, kind: render.rebake_body(src, self.t, w, kind),
        )
        (row,) = [r for r in self.screen() if "↺" in r]
        self.assertEqual(render.visible_len(row), render.width())
        self.assertLess(render.width(), 64)

    def test_a_trim_while_the_second_answer_streams_folds_nothing(self):
        """The indices were taken before the re-ask streamed; a trim in it
        moved every row under them (the render review)."""
        self.answer("All done, the fog rule is fixed.")
        start, cuts = render.answer_mark(), render.cuts()
        render.info("↺ x — asked again", self.t)
        end = render.here()
        self.tr.max_lines = len(self.tr.lines) + 5
        self.tr.TRIM = 3
        for k in range(12):
            render.line(f"second answer, line {k}")
        self.assertNotEqual(render.cuts(), cuts)
        before = list(self.tr.lines)
        self.assertFalse(render.set_aside(start, end, "x", self.t, cuts=cuts))
        self.assertEqual(self.tr.lines, before)

    def test_a_trim_while_the_first_answer_streamed_leaves_no_mark(self):
        self.answer("first line")
        self.tr.max_lines = len(self.tr.lines) + 2
        self.tr.TRIM = 2
        for k in range(6):
            render.line(f"more of the answer {k}")
        self.assertIsNone(render.answer_mark())

    def test_untrimmed_it_still_folds(self):
        """The control."""
        self.answer("All done, the fog rule is fixed.")
        start, cuts = render.answer_mark(), render.cuts()
        render.info("↺ x — asked again", self.t)
        end = render.here()
        self.answer("Not done.")
        self.assertTrue(render.set_aside(start, end, "x", self.t, cuts=cuts))

    def test_a_range_holding_a_block_is_left_alone(self):
        self.answer("Here is the page.")
        start = render.answer_mark()
        render.tool_start("Read", "a.py", self.t)
        render.tool_block(
            "Read",
            "a.py",
            "x",
            self.t,
            ok=True,
            header_printed=True,
            view={"kind": "text", "summary": "1-3 of 3", "items": ["x"]},
        )
        end = render.here()
        before = self.screen()
        self.assertFalse(render.set_aside(start, end, "x", self.t))
        self.assertEqual(self.screen(), before)

    def test_a_new_turn_forgets_the_last_turns_answer(self):
        self.answer("Hello.")
        render.user_line("and now?", self.t)
        self.assertIsNone(render.answer_mark())

    def test_a_turns_card_in_the_range_is_left_alone(self):
        self.answer("Hello.")
        start = render.answer_mark()
        render.user_line("and now?", self.t)
        self.answer("Here.")
        self.assertFalse(render.set_aside(start, render.here(), "x", self.t))

    def test_a_tool_row_after_the_answer_ends_it(self):
        self.answer("Let me check.")
        render.tool_start("Read", "a.py", self.t)
        self.assertIsNone(render.answer_mark())


# --- driven through a real turn ------------------------------------------


def _sse(text: str) -> bytes:
    chunks = [
        {"choices": [{"delta": {"content": text}, "index": 0}]},
        {
            "choices": [{"delta": {}, "finish_reason": "stop", "index": 0}],
            "usage": {"prompt_tokens": 9, "completion_tokens": 1},
        },
    ]
    body = b"".join(
        b"data: " + json.dumps(c).encode() + b"\n\n" for c in chunks
    )
    return body + b"data: [DONE]\n\n"


class _Promises(BaseHTTPRequestHandler):
    """Says it will act and does not; then acts in words, or fails."""

    calls = 0
    second = "Done: the rule now reads the theme."

    def do_POST(self):  # noqa: N802
        self.rfile.read(int(self.headers.get("Content-Length", 0)))
        _Promises.calls += 1
        if _Promises.calls > 1 and _Promises.second is None:
            # A 400 and not a 500: a 500 is retried with backoff,
            # which is a different test and a slow one.
            self.send_response(400)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b'{"error": {"message": "bad request"}}')
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        if _Promises.calls == 1:
            self.wfile.write(
                _sse("I will now update the fog rule and run the tests.")
            )
        else:
            self.wfile.write(_sse(_Promises.second))

    def log_message(self, *a):
        """Silence."""


class TheSayNotDoReask(_Screen):
    @classmethod
    def setUpClass(cls):
        cls.srv = ThreadingHTTPServer(("127.0.0.1", 0), _Promises)
        cls.port = cls.srv.server_address[1]
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()

    def setUp(self):
        super().setUp()
        import importlib

        from yvsai import paths

        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        prev = os.environ.get("YVSAI_HOME")
        os.environ["YVSAI_HOME"] = self.tmp.name
        self.addCleanup(
            lambda: (
                os.environ.__setitem__("YVSAI_HOME", prev)
                if prev
                else os.environ.pop("YVSAI_HOME", None)
            )
        )
        importlib.reload(paths)
        from yvsai.core.dream import run as _dream_run

        self.addCleanup(
            setattr, _dream_run, "maybe_dream", _dream_run.maybe_dream
        )
        _dream_run.maybe_dream = lambda app: None
        _Promises.calls = 0
        self.addCleanup(setattr, _Promises, "second", _Promises.second)

    def run_turn(self):
        from yvsai.core.client import ChatClient
        from yvsai.core.session import Session

        s = Session()
        s.client = ChatClient(f"http://127.0.0.1:{self.port}/v1")
        s.srv.state.running = True
        s._send("fix the fog rule")
        return s

    def test_the_promise_is_set_aside_under_the_answer_that_acted(self):
        self.run_turn()
        self.assertGreaterEqual(_Promises.calls, 2)
        text = "\n".join(self.screen())
        self.assertIn("Done: the rule now reads the theme.", text)
        self.assertNotIn("I will now update", text)
        self.assertIn("The first answer, set aside:", text)

    def test_a_reask_that_fails_leaves_the_first_answer_standing(self):
        _Promises.second = None
        self.run_turn()
        text = "\n".join(self.screen())
        self.assertIn("I will now update the fog rule", text)
        self.assertNotIn("set aside", text)


if __name__ == "__main__":
    unittest.main()
