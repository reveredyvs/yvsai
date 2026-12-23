"""What a smart loop's checker says is on the screen, under the done."""

from __future__ import annotations

import json
import re
import sys
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_loop_gate import _Gate  # noqa: E402
from test_think_rows import _sse  # noqa: E402

_ANSI = re.compile(r"\x1b\[[0-9;]*m")


def _done_round(n: int, calls: int = 1) -> list[dict]:
    """A round of `calls` goal-done calls in one reply, each worded apart so
    the repeat guard lets the second through."""

    def args(i: int) -> str:
        return json.dumps(
            {
                "done": True,
                "evidence": f"parser.py read back ({n}.{i})",
                "asked": "the parser",
                "did": "wrote parser.py",
                "not_done": "nothing",
            }
        )

    return [
        {
            "choices": [
                {
                    "delta": {
                        "tool_calls": [
                            {
                                "index": i,
                                "id": f"g_{n}_{i}",
                                "function": {
                                    "name": "goal",
                                    "arguments": args(i),
                                },
                            }
                            for i in range(calls)
                        ]
                    },
                    "index": 0,
                }
            ]
        },
        {
            "choices": [
                {"delta": {}, "finish_reason": "tool_calls", "index": 0}
            ],
            "usage": {"prompt_tokens": 9, "completion_tokens": 4},
        },
    ]


def _answer() -> list[dict]:
    return [
        {"choices": [{"delta": {"content": "ready"}, "index": 0}]},
        {
            "choices": [{"delta": {}, "finish_reason": "stop", "index": 0}],
            "usage": {"prompt_tokens": 9, "completion_tokens": 1},
        },
    ]


def _stub(rounds: int, calls: int = 1):
    """`rounds` rounds of goal-done calls, then an answer."""

    class _H(BaseHTTPRequestHandler):
        def do_POST(self):  # noqa: N802
            raw = self.rfile.read(int(self.headers.get("Content-Length", 0)))
            try:
                msgs = json.loads(raw or b"{}").get("messages") or []
            except ValueError:
                msgs = []
            done = sum(1 for m in msgs if m.get("role") == "tool") // calls
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            if done < rounds:
                self.wfile.write(_sse(_done_round(done + 1, calls)))
            else:
                self.wfile.write(_sse(_answer()))

        def log_message(self, *a):
            """Silence."""

    return _H


class _Seen(_Gate):
    def turn(self, verdicts, rounds=1, during=None, calls=1):
        """One real turn of a smart loop; returns the screen as text."""
        from yvsai.core import loopdriver
        from yvsai.core.client import ChatClient
        from yvsai.tools.registry import registry
        from yvsai.ui import adapters, render, theme
        from yvsai.ui.screen import Transcript

        s = self.session(row=7)
        self.start(s, "smart :ship the parser")
        self.verdicts = list(verdicts)
        if during is not None:
            # Inside the checker's call, while the goal call is
            # live.
            plain = loopdriver.check

            def watched(app, system, prompt, **kw):
                during()
                return plain(app, system, prompt, **kw)

            p = __import__("unittest.mock").mock.patch.object(
                loopdriver, "check", watched
            )
            p.start()
            self.addCleanup(p.stop)

        was_on = registry.tools_enabled
        registry.tools_enabled = True
        self.addCleanup(setattr, registry, "tools_enabled", was_on)
        srv = ThreadingHTTPServer(("127.0.0.1", 0), _stub(rounds, calls))
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)

        prev = (render._width_hook, render._sink, render._transcript)
        self.addCleanup(render.set_transcript, prev[2])
        self.addCleanup(render.set_sink, prev[1])
        self.addCleanup(render.set_width_hook, prev[0])
        tr = Transcript()
        render.set_width_hook(lambda: 120)
        render.set_sink(tr)
        render.set_transcript(tr)
        render.end_batch()
        render._prev_group = None
        self.addCleanup(render.end_batch)
        self.tr = tr

        s.theme = theme.get("fool")
        s.view = adapters.TranscriptView(tr)
        s.client = ChatClient(f"http://127.0.0.1:{srv.server_address[1]}/v1")
        s._send("carry on")
        return self.screen()

    def screen(self) -> str:
        return _ANSI.sub("", self.tr._compose())


class TheVerdictIsOnTheScreen(_Seen):
    def test_an_agreement_is_drawn(self):
        shown = self.turn(["MET every path reads right"])
        self.assertIn("every path reads right", shown)

    def test_a_disagreement_is_drawn(self):
        shown = self.turn(["GAP the error path is untested"])
        self.assertIn("the error path is untested", shown)

    def test_a_check_that_could_not_run_says_so(self):
        shown = self.turn([None])
        self.assertIn("could not run", shown)
        self.assertIn("paused", shown)

    def test_it_is_drawn_under_the_call_it_judged(self):
        shown = self.turn(["GAP the error path is untested"])
        rows = shown.split("\n")
        goal = next(i for i, r in enumerate(rows) if "Goal" in r)
        said = next(
            i for i, r in enumerate(rows) if "error path is untested" in r
        )
        self.assertLess(goal, said, shown)

    def test_two_judged_dones_in_one_turn_are_both_drawn(self):
        """The same tool twice in a row batches: a row between the two calls
        that does not close the batch is folded by the second."""
        shown = self.turn(
            ["GAP the error path is untested", "MET it is tested now"],
            rounds=2,
        )
        self.assertIn("the error path is untested", shown)
        self.assertIn("it is tested now", shown)

    def test_two_in_one_reply_are_both_drawn(self):
        """No round boundary between them to close the batch: the row closes it
        itself, or the second call folds the first's verdict into its head."""
        shown = self.turn(
            ["GAP the error path is untested", "MET it is tested now"],
            calls=2,
        )
        self.assertIn("the error path is untested", shown)
        self.assertIn("it is tested now", shown)


class TheSpinnerStoppingDoesNotLoseIt(_Seen):
    def test_a_stopped_spinner_mid_check_still_waits_for_the_call(self):
        """A control for keying the wait on the live row: the spinner's stop
        clears it (`clear_live_tool`) with the call still running, and then the
        row is drawn at once."""
        from yvsai.ui import render

        shown = self.turn(
            ["GAP the error path is untested"], during=render.clear_live_tool
        )
        self.assertIn("the error path is untested", shown)


class WhileItReadsTheRowSaysSo(_Seen):
    def test_the_live_row_names_the_checker(self):
        from yvsai.ui import render

        seen: list[str] = []

        def look():
            render.pulse_live_tool()
            seen.append(self.screen())

        self.turn(["MET fine"], during=look)
        live = [r for r in seen[0].split("\n") if "Goal" in r]
        self.assertTrue(live, seen[0])
        self.assertIn("checker", live[-1].lower(), live)


if __name__ == "__main__":
    unittest.main()
