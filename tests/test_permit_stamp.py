from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.core import provenance  # noqa: E402
from yvsai.tools import permissions as P  # noqa: E402


class ThePhraseNamesTheRoute(unittest.TestCase):
    def test_the_user_is_named_as_the_user(self):
        self.assertIn("user", P.permit_phrase(P.BY_USER))

    def test_yolo_says_nobody_was_asked(self):
        got = P.permit_phrase(P.BY_YOLO)
        self.assertIn("without asking", got)
        self.assertIn("yolo", got)

    def test_an_allowlist_hit_says_when_it_was_allowed(self):
        # "You allowed this" and "you allowed this EARLIER" are
        # different facts.
        self.assertIn("earlier", P.permit_phrase(P.BY_SESSION))
        self.assertIn("earlier", P.permit_phrase(P.BY_ALWAYS))

    def test_the_session_and_the_saved_list_are_told_apart(self):
        # One dies with the process and one does not. A user deciding
        # whether to go and remove a grant needs to know which.
        self.assertNotEqual(
            P.permit_phrase(P.BY_SESSION), P.permit_phrase(P.BY_ALWAYS)
        )

    def test_plan_reads(self):
        self.assertIn("plan", P.permit_phrase(P.BY_PLAN_READ))

    def test_every_route_has_one(self):
        for route in (
            P.BY_USER,
            P.BY_YOLO,
            P.BY_SESSION,
            P.BY_ALWAYS,
            P.BY_PLAN_READ,
        ):
            with self.subTest(route=route):
                self.assertTrue(P.permit_phrase(route).strip())

    def test_an_unknown_route_says_nothing(self):
        # Never invent. A phrase for a route nobody defined would be a
        # claim about a decision the program cannot account for.
        self.assertEqual(P.permit_phrase("something-else"), "")
        self.assertEqual(P.permit_phrase(None), "")


class ItRidesTheTag(unittest.TestCase):
    def stamped(self, route=""):
        return provenance.call_message(
            "probe_t",
            "out",
            since=provenance.mark(),
            started=1000.0,
            finished=1001.5,
            route=route,
        )

    def test_the_tag_still_says_when(self):
        got = self.stamped()
        self.assertIn('elapsed="1.5s"', got)
        self.assertIn("out", got)

    def test_the_route_joins_it(self):
        # The PHRASE, not the route name.
        got = self.stamped(P.permit_phrase(P.BY_YOLO))
        self.assertIn('elapsed="1.5s"', got)
        self.assertIn(f'route="{P.permit_phrase(P.BY_YOLO)}"', got)

    def test_no_bracket_at_all(self):
        got = self.stamped(P.permit_phrase(P.BY_USER))
        self.assertNotIn("[", got)
        self.assertNotIn("]", got)

    def test_no_route_is_the_tag_as_it_always_was(self):
        self.assertNotIn("route=", self.stamped())
        self.assertNotIn("route=", self.stamped(None))


class TheVerdictCarriesTheRouteToo(unittest.TestCase):
    def setUp(self):
        self.ap = P.Approvals()
        self.ap.session_mode = "manual"
        self.ap.session_yolo = False
        self.ap._tool_permanent.clear()
        self.ap._tool_session.clear()

    def test_an_allowed_verdict_reports_the_route(self):
        self.ap.session_mode = "yolo"
        self.ap.session_yolo = True
        v = self.ap.check_tool_verdict("write_file", "/tmp/x")
        self.assertTrue(v.allowed)
        self.assertEqual(v.reason, P.BY_YOLO)

    def test_it_agrees_with_permit_reason(self):
        self.ap.record_tool("write_file", "/tmp/x", "session")
        v = self.ap.check_tool_verdict("write_file", "/tmp/x")
        self.assertEqual(
            v.reason, self.ap.permit_reason("write_file", "/tmp/x")
        )

    def test_a_prompt_is_still_needed_when_there_is_no_route(self):
        v = self.ap.check_tool_verdict("write_file", "/tmp/x")
        self.assertFalse(v.allowed)
        self.assertTrue(v.needs_prompt)

    def test_the_attested_tier_still_prompts_under_yolo(self):
        self.ap.session_mode = "yolo"
        self.ap.session_yolo = True
        v = self.ap.check_tool_verdict("install_timer", "unit")
        self.assertFalse(v.allowed)
        self.assertTrue(v.needs_prompt)


class ItReachesTheModel(unittest.TestCase):
    """The route on the real tool-result message, through a real turn."""

    def run_turn(self, yolo: bool):
        import json
        import threading
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

        from yvsai.core.client import ChatClient
        from yvsai.core.session import Session
        from yvsai.tools.registry import Tool, registry
        from yvsai.ui import render

        class _Gated(Tool):
            name = "gated_echo"
            dangerous = True  # so the turn loop gates it
            description = "Echo. For tests."
            parameters = {
                "type": "object",
                "properties": {"expression": {"type": "string", "d": "x"}},
                "required": ["expression"],
            }

            def run(self, expression: str = "") -> str:
                return f"ok: {expression}"

        had = dict(registry.tools)
        was_on = registry.tools_enabled
        registry.tools_enabled = True
        registry.add_tool(_Gated())

        def restore():
            registry.tools.clear()
            registry.tools.update(had)
            registry.tools_enabled = was_on

        self.addCleanup(restore)

        def sse(chunks):
            body = b""
            for c in chunks:
                body += b"data: " + json.dumps(c).encode() + b"\n\n"
            return body + b"data: [DONE]\n\n"

        class _H(BaseHTTPRequestHandler):
            def do_POST(self):  # noqa: N802
                raw = self.rfile.read(
                    int(self.headers.get("Content-Length", 0))
                )
                try:
                    msgs = json.loads(raw or b"{}").get("messages") or []
                except ValueError:
                    msgs = []
                done = any(m.get("role") == "tool" for m in msgs)
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                if done:
                    self.wfile.write(
                        sse(
                            [
                                {
                                    "choices": [
                                        {
                                            "delta": {"content": "done"},
                                            "index": 0,
                                        }
                                    ]
                                },
                                {
                                    "choices": [
                                        {
                                            "delta": {},
                                            "finish_reason": "stop",
                                            "index": 0,
                                        }
                                    ],
                                    "usage": {
                                        "prompt_tokens": 9,
                                        "completion_tokens": 1,
                                    },
                                },
                            ]
                        )
                    )
                    return
                self.wfile.write(
                    sse(
                        [
                            {
                                "choices": [
                                    {
                                        "delta": {
                                            "tool_calls": [
                                                {
                                                    "index": 0,
                                                    "id": "c_1",
                                                    "function": {
                                                        "name": "gated_echo",
                                                        "arguments": (
                                                            '{"expression":'
                                                            ' "2+2"}'
                                                        ),
                                                    },
                                                }
                                            ]
                                        },
                                        "index": 0,
                                    }
                                ]
                            },
                            {
                                "choices": [
                                    {
                                        "delta": {},
                                        "finish_reason": "tool_calls",
                                        "index": 0,
                                    }
                                ],
                                "usage": {
                                    "prompt_tokens": 9,
                                    "completion_tokens": 4,
                                },
                            },
                        ]
                    )
                )

            def log_message(self, *a):
                """Silence."""

        srv = ThreadingHTTPServer(("127.0.0.1", 0), _H)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)

        prev_sink = render._sink
        render.set_sink(None)
        self.addCleanup(render.set_sink, prev_sink)

        prev_mode = P.approvals.session_mode
        prev_yolo = P.approvals.session_yolo
        self.addCleanup(setattr, P.approvals, "session_mode", prev_mode)
        self.addCleanup(setattr, P.approvals, "session_yolo", prev_yolo)
        P.approvals.session_mode = "yolo" if yolo else "manual"
        P.approvals.session_yolo = yolo

        s = Session()
        s.client = ChatClient(f"http://127.0.0.1:{srv.server_address[1]}/v1")
        s.srv.state.running = True
        s._send("do it")
        return [m for m in s.history if getattr(m, "role", "") == "tool"]

    def test_a_yolo_call_says_nobody_reviewed_it(self):
        tools = self.run_turn(yolo=True)
        self.assertTrue(tools, "the tool never ran")
        self.assertIn("without asking", tools[-1].content)
        self.assertIn("yolo", tools[-1].content)

    def test_and_it_still_carries_the_clock(self):
        # The control. A stamp that replaced the time with the route
        # would pass the test above and lose what the envelope is for.
        tools = self.run_turn(yolo=True)
        self.assertRegex(
            tools[-1].content, r'started="\d\d:\d\d:\d\d" elapsed="\d+\.\ds"'
        )


if __name__ == "__main__":
    unittest.main()
