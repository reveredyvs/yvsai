"""The trace rows the side column reads."""

from __future__ import annotations

import json
import sys
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tests"))

from test_think_rows import _says, _sse  # noqa: E402

from yvsai.tools.registry import Tool  # noqa: E402

DOING = "Changing the counter file so the next step can read the new value"


class _Act(Tool):
    """A tool that asks for approval: `dangerous`, writing nothing."""

    dangerous = True
    parameters = {
        "type": "object",
        "properties": {"what": {"type": "string", "description": "x"}},
        "required": ["what"],
    }

    def __init__(self) -> None:
        self.name = "side_act"
        self.description = "Pretends to change something. For tests."

    def run(self, what: str = "") -> str:
        return f"changed {what}"

    def view(self, args, result):
        return {"kind": "text", "summary": "changed it"}


def _stub():
    call = {
        "choices": [
            {
                "delta": {
                    "tool_calls": [
                        {
                            "index": 0,
                            "id": "call_side_1",
                            "function": {
                                "name": "side_act",
                                "arguments": json.dumps(
                                    {"what": "counter", "doing": DOING}
                                ),
                            },
                        }
                    ]
                },
                "index": 0,
            }
        ]
    }
    end = {
        "choices": [{"delta": {}, "finish_reason": "tool_calls", "index": 0}],
        "usage": {"prompt_tokens": 9, "completion_tokens": 4},
    }

    class _H(BaseHTTPRequestHandler):
        def do_POST(self):  # noqa: N802
            raw = self.rfile.read(int(self.headers.get("Content-Length", 0)))
            msgs = json.loads(raw or b"{}").get("messages") or []
            done = any(m.get("role") == "tool" for m in msgs)
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            self.wfile.write(_sse(_says("done") if done else [call, end]))

        def log_message(self, *a):
            """Silence."""

    return _H


class _Run(unittest.TestCase):
    def run_turn(self, mode: str, answer: str = "once"):
        from yvsai.core import trace
        from yvsai.core.client import ChatClient
        from yvsai.core.session import Session
        from yvsai.tools import permissions
        from yvsai.tools.registry import registry

        had = dict(registry.tools)
        was_on = registry.tools_enabled
        registry.tools_enabled = True
        registry.add_tool(_Act())
        ap = permissions.approvals
        was = (ap.session_mode, ap.session_yolo)
        ap.session_mode = mode
        ap.session_yolo = mode == "yolo"

        def restore():
            registry.tools.clear()
            registry.tools.update(had)
            registry.tools_enabled = was_on
            ap.session_mode, ap.session_yolo = was

        self.addCleanup(restore)
        srv = ThreadingHTTPServer(("127.0.0.1", 0), _stub())
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        s = Session()
        s.client = ChatClient(f"http://127.0.0.1:{srv.server_address[1]}/v1")
        s.srv.state.running = True
        s.approval_prompt = lambda *a, **k: answer
        rows: list[tuple[str, dict]] = []
        real = trace.event

        def spy(kind, **kw):
            rows.append((kind, kw))
            return real(kind, **kw)

        with mock.patch.object(trace, "event", spy):
            s._send("bump the counter")
        return rows


class ATracedCallSaysItsSummary(_Run):
    def test_the_result_row_carries_the_call_id_and_summary(self):
        rows = self.run_turn("yolo")
        res = [kw for k, kw in rows if k == "tool_result"]
        self.assertEqual(len(res), 1)
        self.assertEqual(res[0].get("call_id"), "call_side_1")
        self.assertEqual(res[0].get("summary"), "changed it")

    def test_the_run_row_carries_the_call_id(self):
        rows = self.run_turn("yolo")
        run = [kw for k, kw in rows if k == "tool_run"]
        self.assertEqual(run[0].get("call_id"), "call_side_1")

    def test_a_call_that_ran_unasked_has_a_route_row(self):
        rows = self.run_turn("yolo")
        routes = [kw for k, kw in rows if k == "tool_route"]
        self.assertEqual(len(routes), 1)
        r = routes[0]
        self.assertEqual(r["route"], "yolo")
        self.assertIs(r["acts"], True)
        self.assertEqual(r["tool"], "side_act")
        self.assertEqual(r["call_id"], "call_side_1")
        self.assertTrue(r["row"])


class AnApprovedCallHasNoRouteRow(_Run):
    def test_a_card_answered_yes_is_not_unasked(self):
        rows = self.run_turn("manual", answer="once")
        self.assertTrue([1 for k, _ in rows if k == "tool_result"])
        self.assertEqual([kw for k, kw in rows if k == "tool_route"], [])


if __name__ == "__main__":
    unittest.main()
