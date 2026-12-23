"""While the model works, the indicator names no tool."""

from __future__ import annotations

import json
import sys
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tests"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from test_think_rows import _call, _register_tools, _says, _sse  # noqa: E402


class _Recorder:
    """The turn's indicator, as the terminal's is: one object for the whole
    turn, written by the loop and read by a clock."""

    def __init__(self, label: str = "") -> None:
        self.label = label
        self.direction = "up"
        self.tokens = 0
        self._running = True

    @property
    def running(self) -> bool:
        return self._running

    def start(self) -> None:
        self._running = True

    def stop(self) -> None:
        self._running = False


class TheModelsRoundNamesNoTool(unittest.TestCase):
    def run_turn(self, start_label: str = ""):
        from yvsai.core.client import ChatClient
        from yvsai.core.session import Session
        from yvsai.ui import adapters, render, theme
        from yvsai.ui.screen import Transcript

        _register_tools(self, ["alpha_echo"])
        seen: list[str] = []
        holder: dict = {}

        class _H(BaseHTTPRequestHandler):
            def do_POST(self):  # noqa: N802
                raw = self.rfile.read(
                    int(self.headers.get("Content-Length", 0))
                )
                msgs = json.loads(raw or b"{}").get("messages") or []
                done = sum(1 for m in msgs if m.get("role") == "tool")
                # What the indicator says while this request
                # waits.
                seen.append(holder["s"]._activity.label)
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                chunks = _call(done + 1, "alpha_echo") if done < 2 else []
                self.wfile.write(_sse(chunks or _says("four")))

            def log_message(self, *a):
                """Silence."""

        srv = ThreadingHTTPServer(("127.0.0.1", 0), _H)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)

        prev = (render._width_hook, render._sink, render._transcript)
        self.addCleanup(render.set_transcript, prev[2])
        self.addCleanup(render.set_sink, prev[1])
        self.addCleanup(render.set_width_hook, prev[0])
        tr = Transcript()
        render.set_width_hook(lambda: 100)
        render.set_sink(tr)
        render.set_transcript(tr)
        render.end_batch()
        self.addCleanup(render.end_batch)

        s = Session()
        s.theme = theme.get("fool")
        s.view = adapters.TranscriptView(tr)
        s.client = ChatClient(f"http://127.0.0.1:{srv.server_address[1]}/v1")
        s.srv.state.running = True
        rec = _Recorder(start_label)
        s._activity = rec
        holder["s"] = s
        render.user_line("what is two plus two", s.t)
        s._send("what is two plus two")
        return seen, rec

    def test_a_request_after_a_call_does_not_name_the_call(self):
        seen, _rec = self.run_turn()
        self.assertEqual(len(seen), 3, seen)
        # The first request: nothing has run yet.
        self.assertEqual(seen[0], "")
        self.assertEqual(seen[1:], ["", ""], seen)

    def test_a_commands_own_word_is_left_alone(self):
        # A turn a slash command started keeps that command's word
        # until a call writes over it: only a call's own name is taken
        # off.
        seen, _rec = self.run_turn(start_label="init")
        self.assertEqual(seen[0], "init")


if __name__ == "__main__":
    unittest.main()
