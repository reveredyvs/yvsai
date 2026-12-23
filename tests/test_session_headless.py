"""A Session with no terminal."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))


import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


def _sse(chunks: list[dict]) -> bytes:
    body = b""
    for c in chunks:
        body += b"data: " + json.dumps(c).encode() + b"\n\n"
    return body + b"data: [DONE]\n\n"


def _tool_sse() -> bytes:
    """A reply that calls `compute`, then answers."""
    return _sse(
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
                                        "name": "compute",
                                        "arguments": '{"expression": "2+2"}',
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
                    {"delta": {}, "finish_reason": "tool_calls", "index": 0}
                ],
                "usage": {"prompt_tokens": 9, "completion_tokens": 1},
            },
        ]
    )


def _register_builtins(case) -> None:
    """Give a bare `Session` the built-in toolbelt, and take it back after."""
    from yvsai.tools.builtin import BUILTIN_TOOLS
    from yvsai.tools.registry import registry

    before = dict(registry.tools)
    for tl in BUILTIN_TOOLS:
        registry.add_tool(tl)
    case.addCleanup(
        lambda: registry.tools.clear() or registry.tools.update(before)
    )


class _ToolStub(BaseHTTPRequestHandler):
    """One tool call on the first request, a plain answer on the next."""

    calls = 0

    def do_POST(self):  # noqa: N802
        self.rfile.read(int(self.headers.get("Content-Length", 0)))
        _ToolStub.calls += 1
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        if _ToolStub.calls == 1:
            self.wfile.write(_tool_sse())
            return
        self.wfile.write(
            _sse(
                [
                    {"choices": [{"delta": {"content": "done"}, "index": 0}]},
                    {
                        "choices": [
                            {"delta": {}, "finish_reason": "stop", "index": 0}
                        ],
                        "usage": {"prompt_tokens": 9, "completion_tokens": 1},
                    },
                ]
            )
        )

    def log_message(self, *a):
        """Silence."""


class _RefusalStub(BaseHTTPRequestHandler):
    """Reasoning, then a content_filter refusal."""

    def do_POST(self):  # noqa: N802
        self.rfile.read(int(self.headers.get("Content-Length", 0)))
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        self.wfile.write(
            _sse(
                [
                    {
                        "choices": [
                            {
                                "delta": {
                                    "reasoning_content": "I should not."
                                },
                                "index": 0,
                            }
                        ]
                    },
                    {
                        "choices": [
                            {
                                "delta": {},
                                "finish_reason": "content_filter",
                                "index": 0,
                            }
                        ],
                        "usage": {
                            "prompt_tokens": 9,
                            "completion_tokens": 0,
                        },
                    },
                ]
            )
        )

    def log_message(self, *a):
        """Silence."""


class _Stub(BaseHTTPRequestHandler):
    def do_POST(self):  # noqa: N802
        self.rfile.read(int(self.headers.get("Content-Length", 0)))
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        self.wfile.write(
            _sse(
                [
                    {"choices": [{"delta": {"content": "hello"}, "index": 0}]},
                    {
                        "choices": [
                            {"delta": {}, "finish_reason": "stop", "index": 0}
                        ],
                        "usage": {"prompt_tokens": 9, "completion_tokens": 1},
                    },
                ]
            )
        )

    def log_message(self, *a):
        """Silence."""


class TestSessionConstructs(unittest.TestCase):
    def test_a_session_has_the_turn_loop_state(self):
        from yvsai.core.session import Session

        s = Session()
        self.assertEqual(s.history, [])
        self.assertIsInstance(s.settings, dict)
        self.assertIsNone(s.client)
        self.assertIsNone(s.remote)

    def test_a_session_has_a_null_view_by_default(self):
        """A Session nobody has given a front end still runs: the turn loop
        calls view methods unconditionally."""
        from yvsai.core.session import Session
        from yvsai.core.view import NullTurnView

        self.assertIsInstance(Session().view, NullTurnView)

    def test_session_module_does_not_import_the_terminal(self):
        """The line is prompt_toolkit, not `yvsai.ui`."""
        import ast

        src = (ROOT / "src/yvsai/core/session.py").read_text()
        imported = set()
        for node in ast.walk(ast.parse(src)):
            if isinstance(node, ast.Import):
                imported.update(a.name for a in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported.add(node.module)

        forbidden = ("prompt_toolkit", "yvsai.ui.screen", "yvsai.ui.palette")
        for name in sorted(imported):
            for bad in forbidden:
                self.assertFalse(
                    name == bad or name.startswith(bad + "."),
                    f"core/session.py imports {name}, which is the terminal",
                )


class TestReplIsASession(unittest.TestCase):
    def test_repl_subclasses_session(self):
        from yvsai.app import Repl
        from yvsai.core.session import Session

        self.assertTrue(issubclass(Repl, Session))


class TestTurnLoopLivesOnSession(unittest.TestCase):
    def test_send_and_turn_are_defined_on_session(self):
        """Defined on Session so a process with no terminal gets them without
        importing app.py, which imports prompt_toolkit at module level."""
        from yvsai.core.session import Session

        self.assertIn("_send", Session.__dict__)
        self.assertIn("_turn", Session.__dict__)

    def test_repl_does_not_redefine_the_turn_loop(self):
        from yvsai.app import Repl

        self.assertNotIn("_send", Repl.__dict__)
        self.assertNotIn("_turn", Repl.__dict__)


class TestHeadlessTurn(unittest.TestCase):
    """The whole point of the extraction, end to end."""

    @classmethod
    def setUpClass(cls):
        cls.srv = ThreadingHTTPServer(("127.0.0.1", 0), _Stub)
        cls.port = cls.srv.server_address[1]
        cls.thread = threading.Thread(
            target=cls.srv.serve_forever, daemon=True
        )
        cls.thread.start()
        cls.tsrv = ThreadingHTTPServer(("127.0.0.1", 0), _ToolStub)
        cls.port_tool = cls.tsrv.server_address[1]
        cls.tthread = threading.Thread(
            target=cls.tsrv.serve_forever, daemon=True
        )
        cls.tthread.start()
        cls.rsrv = ThreadingHTTPServer(("127.0.0.1", 0), _RefusalStub)
        cls.port_refuse = cls.rsrv.server_address[1]
        cls.rthread = threading.Thread(
            target=cls.rsrv.serve_forever, daemon=True
        )
        cls.rthread.start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()
        cls.tsrv.shutdown()
        cls.tsrv.server_close()
        cls.rsrv.shutdown()
        cls.rsrv.server_close()

    def test_a_refusal_is_reported_on_screen_not_swallowed(self):
        """A content_filter refusal after reasoning must say so and stop."""
        import io
        import re

        from yvsai.core.client import ChatClient
        from yvsai.core.session import Session
        from yvsai.ui import render

        buf = io.StringIO()
        render.set_sink(buf)
        self.addCleanup(render.set_sink, None)

        s = Session()
        s.client = ChatClient(f"http://127.0.0.1:{self.port_refuse}/v1")
        s.srv.state.running = True
        s._send("do the thing")

        plain = re.sub(r"\033\[[0-9;]*m", "", buf.getvalue())
        self.assertIn("content_filter", plain)

    def test_a_session_with_no_terminal_completes_a_turn(self):
        from yvsai.core.client import ChatClient
        from yvsai.core.session import Session

        s = Session()
        s.client = ChatClient(f"http://127.0.0.1:{self.port}/v1")
        s.srv.state.running = True
        s._send("say hello")

        answers = [
            m.content
            for m in s.history
            if m.role == "assistant" and isinstance(m.content, str)
        ]
        self.assertIn("hello", " ".join(answers))

    def test_a_subclass_can_supply_its_own_stream_writer(self):
        """The seam a browser session needs."""
        from yvsai.core.client import ChatClient
        from yvsai.core.session import Session

        seen = []

        class Recording(Session):
            def _new_stream_writer(self):
                class W:
                    def feed(self, chunk):
                        seen.append(chunk)

                    def close(self):
                        pass

                return W()

        s = Recording()
        s.client = ChatClient(f"http://127.0.0.1:{self.port}/v1")
        s.srv.state.running = True
        s._send("say hello")

        self.assertIn("hello", "".join(seen))

    def test_the_default_stream_writer_is_the_renderers(self):
        """A control."""
        from yvsai.core.session import Session
        from yvsai.ui import render

        self.assertIsInstance(
            Session()._new_stream_writer(), render.StreamWriter
        )

    def test_a_subclass_sees_every_tool_call_and_its_view(self):
        """The seam the five tool renderers hang off."""
        from yvsai.core.client import ChatClient
        from yvsai.core.session import Session

        _ToolStub.calls = 0
        seen = []

        class Recording(Session):
            def _tool_block(self, display, header, result, t, **kw):
                seen.append((display, header, kw.get("ok"), kw.get("view")))

        s = Recording()
        _register_builtins(self)
        s.client = ChatClient(f"http://127.0.0.1:{self.port_tool}/v1")
        s.srv.state.running = True
        s._send("add two and two")

        self.assertTrue(seen, "no tool call reached the seam")
        display, header, ok, view = seen[0]
        # A real call that really succeeded, not an unknown-tool error
        # wearing the same shape.
        self.assertEqual(display, "Compute")
        self.assertTrue(ok)
        # The whole reason the seam carries `kw`: `dispatch_view`
        # already computed this and it is what a browser's renderers
        # key off.
        self.assertIsInstance(view, dict)

    def test_the_default_tool_block_still_renders_into_the_sink(self):
        """A control, and it pins the reason the base is not `pass`."""
        import io

        from yvsai.core.client import ChatClient
        from yvsai.core.session import Session
        from yvsai.ui import render

        _ToolStub.calls = 0
        _register_builtins(self)
        buf = io.StringIO()
        render.set_sink(buf)
        self.addCleanup(render.set_sink, None)

        s = Session()
        s.client = ChatClient(f"http://127.0.0.1:{self.port_tool}/v1")
        s.srv.state.running = True
        s._send("add two and two")

        # Stripped, and on the tool block's OWN line.
        import re

        plain = re.sub(r"\033\[[0-9;]*m", "", buf.getvalue())
        self.assertIn("⤷", plain)
        self.assertIn("4", plain)

    def test_it_never_touched_a_screen(self):
        from yvsai.core.client import ChatClient
        from yvsai.core.session import Session
        from yvsai.core.view import NullTurnView

        s = Session()
        s.client = ChatClient(f"http://127.0.0.1:{self.port}/v1")
        s.srv.state.running = True
        s._send("say hello")

        self.assertIsNone(s.screen)
        self.assertIsInstance(s.view, NullTurnView)


class TestChildUsesSession(unittest.TestCase):
    def test_child_runtime_does_not_import_repl(self):
        """A child has no terminal, so importing app.py to get a turn loop
        pulled prompt_toolkit into every child process."""
        src = (ROOT / "src/yvsai/core/child.py").read_text()
        self.assertNotIn("from yvsai.app import Repl", src)

    def test_child_configures_the_sandbox(self):
        """Whatever route a child takes to a turn loop, the fence has to be
        configured on it."""
        src = (ROOT / "src/yvsai/core/child.py").read_text()
        self.assertIn("configure(", src)


if __name__ == "__main__":
    unittest.main()
