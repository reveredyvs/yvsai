from __future__ import annotations

import base64
import json
import sys
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.mcp import http as mcp_http  # noqa: E402
from yvsai.mcp import protocol as P  # noqa: E402
from yvsai.mcp.client import Client  # noqa: E402

TOOLS = [
    {
        "name": "echo",
        "description": "echo it back",
        "inputSchema": {
            "type": "object",
            "properties": {"text": {"type": "string"}},
        },
    },
    # `number` may not carry x-mcp-header, so a conforming client drops
    # this tool and keeps the rest of the server usable.
    {
        "name": "bad_header",
        "description": "invalid annotation",
        "inputSchema": {
            "type": "object",
            "properties": {"n": {"type": "number", "x-mcp-header": "N"}},
        },
    },
]


def _handler(era: str, seen: dict):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *a):
            pass

        def _send(self, code, payload, headers=None):
            body = json.dumps(payload).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            for k, v in (headers or {}).items():
                self.send_header(k, v)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _send_sse(self, events):
            body = b"".join(
                f"data: {json.dumps(e)}\n\n".encode() for e in events
            )
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self):
            n = int(self.headers.get("Content-Length") or 0)
            msg = json.loads(self.rfile.read(n) or b"{}")
            rid, method = msg.get("id"), msg.get("method")
            params = msg.get("params") or {}
            seen.setdefault("headers", []).append(
                {k.lower(): v for k, v in self.headers.items()}
            )
            seen.setdefault("bodies", []).append(msg)

            # What a conforming server MUST check.
            want = params.get("name") or params.get("uri")
            got = self.headers.get("Mcp-Name")
            if got and got.startswith("=?base64?"):
                got = base64.b64decode(got[9:-2]).decode()
            if self.headers.get("Mcp-Method") != method or (
                want is not None and got != want
            ):
                return self._send(
                    400,
                    {
                        "jsonrpc": "2.0",
                        "id": rid,
                        "error": {
                            "code": -32020,
                            "message": "Header mismatch",
                        },
                    },
                )

            if method == "server/discover":
                if era == "legacy":
                    return self._send(
                        404,
                        {
                            "jsonrpc": "2.0",
                            "id": rid,
                            "error": {
                                "code": -32601,
                                "message": "Method not found",
                            },
                        },
                    )
                return self._send(
                    200,
                    {
                        "jsonrpc": "2.0",
                        "id": rid,
                        "result": {
                            "resultType": "complete",
                            "supportedVersions": [P.MODERN_VERSION],
                            "capabilities": {"tools": {}},
                            "_meta": {
                                P.META_SERVER_INFO: {
                                    "name": "fake-http",
                                    "version": "1.0",
                                }
                            },
                        },
                    },
                )

            if method == "initialize":
                seen["initialized"] = True
                return self._send(
                    200,
                    {
                        "jsonrpc": "2.0",
                        "id": rid,
                        "result": {
                            "protocolVersion": "2025-06-18",
                            "capabilities": {"tools": {}},
                            "serverInfo": {
                                "name": "fake-http",
                                "version": "1.0",
                            },
                        },
                    },
                    headers={"Mcp-Session-Id": "sess-123"},
                )

            if method == "tools/list":
                result = {"tools": TOOLS}
                if era == "modern":
                    result["resultType"] = "complete"
                return self._send(
                    200, {"jsonrpc": "2.0", "id": rid, "result": result}
                )

            if method == "tools/call" and params.get("name") == "confirm":
                # Gmail's shape over HTTP: a question first, as
                # one JSON body, then the answer on a retry
                # that echoes the state.
                answers = params.get("inputResponses")
                if answers is None:
                    out = {
                        "resultType": "input_required",
                        "inputRequests": {
                            "ok": {
                                "method": "elicitation/create",
                                "params": {"message": "Read this thread?"},
                            }
                        },
                        "requestState": "opaque/+=",
                    }
                else:
                    action = (answers.get("ok") or {}).get("action")
                    out = {
                        "resultType": "complete",
                        "content": [
                            {
                                "type": "text",
                                "text": f"{action} "
                                f"{params.get('requestState')}",
                            }
                        ],
                    }
                return self._send(
                    200, {"jsonrpc": "2.0", "id": rid, "result": out}
                )

            if method == "tools/call":
                out = {
                    "content": [
                        {
                            "type": "text",
                            "text": str(
                                (params.get("arguments") or {}).get("text", "")
                            ),
                        }
                    ]
                }
                if era == "modern":
                    out["resultType"] = "complete"
                return self._send_sse(
                    [
                        {
                            "jsonrpc": "2.0",
                            "method": "notifications/progress",
                            "params": {"progress": 1},
                        },
                        {"jsonrpc": "2.0", "id": rid, "result": out},
                    ]
                )

            return self._send(
                404,
                {
                    "jsonrpc": "2.0",
                    "id": rid,
                    "error": {"code": -32601, "message": "?"},
                },
            )

    return Handler


class HttpLegacy(unittest.TestCase):
    ERA = "legacy"

    def setUp(self):
        self.seen: dict = {}
        self.httpd = ThreadingHTTPServer(
            ("127.0.0.1", 0), _handler(self.ERA, self.seen)
        )
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.addCleanup(self.httpd.server_close)
        self.addCleanup(self.httpd.shutdown)
        self.url = f"http://127.0.0.1:{self.httpd.server_port}/mcp"

    def client(self) -> Client:
        c = Client("srv", mcp_http.HttpTransport("srv", self.url))
        c.connect()
        self.addCleanup(c.close)
        return c

    def test_era_detection(self):
        c = self.client()
        self.assertFalse(c.modern)
        self.assertEqual(c.version, "2025-06-18")
        self.assertTrue(self.seen.get("initialized"))

    def test_session_id_is_captured_and_echoed(self):
        """A legacy server mints one on initialize; not echoing it makes every
        later request look like a new client."""
        c = self.client()
        self.assertEqual(c.transport.session_id, "sess-123")
        c.list_tools()
        self.assertEqual(
            self.seen["headers"][-1]["mcp-session-id"], "sess-123"
        )

    def test_a_call_satisfies_a_strict_server(self):
        c = self.client()
        text, ok = c.call_tool("echo", {"text": "over http"})
        self.assertTrue(ok, text)
        self.assertEqual(text, "over http")

    def test_headers_mirror_the_body(self):
        c = self.client()
        c.call_tool("echo", {"text": "x"})
        last = self.seen["headers"][-1]
        self.assertEqual(last["mcp-method"], "tools/call")
        self.assertEqual(last["mcp-name"], "echo")
        self.assertEqual(last["mcp-protocol-version"], c.version)
        self.assertIn("application/json", last["accept"])
        self.assertIn("text/event-stream", last["accept"])

    def test_sse_stream_with_a_leading_notification(self):
        """The progress notification must not be mistaken for the response."""
        c = self.client()
        self.assertEqual(
            c.call_tool("echo", {"text": "streamed"}), ("streamed", True)
        )

    def test_one_bad_annotation_drops_one_tool(self):
        c = self.client()
        names = [t["name"] for t in c.list_tools()]
        self.assertEqual(names, ["echo"])
        self.assertTrue(c.rejected)
        self.assertIn("bad_header", c.rejected[0])


class HttpModern(HttpLegacy):
    ERA = "modern"

    def test_era_detection(self):
        c = self.client()
        self.assertTrue(c.modern)
        self.assertEqual(c.version, P.MODERN_VERSION)
        self.assertIsNone(self.seen.get("initialized"))

    def test_session_id_is_captured_and_echoed(self):
        """Sessions are gone in this revision."""
        c = self.client()
        self.assertEqual(c.transport.session_id, "")
        c.list_tools()
        self.assertNotIn("mcp-session-id", self.seen["headers"][-1])

    def test_every_request_carries_its_own_metadata(self):
        """Statelessness: the server keeps nothing, so each request must
        declare its version and the client's capabilities."""
        c = self.client()
        c.call_tool("echo", {"text": "x"})
        meta = (self.seen["bodies"][-1].get("params") or {}).get("_meta") or {}
        self.assertEqual(meta[P.META_VERSION], P.MODERN_VERSION)
        self.assertIn(P.META_CLIENT_CAPS, meta)
        self.assertEqual(meta[P.META_CLIENT_INFO]["name"], "yvsai")


if __name__ == "__main__":
    unittest.main()


class HttpConfirmation(unittest.TestCase):
    """A server's question answered over Streamable HTTP, where the Gmail
    server lives."""

    def test_it(self):
        from yvsai.mcp import elicit as E

        seen: dict = {}
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), _handler("modern", seen))
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)
        put = []

        def card(qs, timeout):
            put.append(qs)
            return [([E.ALLOW], "")]

        c = Client(
            "gmail",
            mcp_http.HttpTransport(
                "gmail", f"http://127.0.0.1:{httpd.server_port}/mcp"
            ),
            asker=lambda: card,
        )
        c.connect()
        self.addCleanup(c.close)
        text, ok = c.call_tool("confirm", {"threadId": "1a22"})
        self.assertTrue(ok, text)
        self.assertEqual(text, "accept opaque/+=")
        calls = [b for b in seen["bodies"] if b.get("method") == "tools/call"]
        self.assertEqual(len(calls), 2)
        self.assertNotEqual(calls[0]["id"], calls[1]["id"])
        meta = calls[0]["params"]["_meta"]
        self.assertEqual(meta[P.META_CLIENT_CAPS], P.ASKING)
        self.assertIn("1a22", put[0][0].question)


class RedirectsAreRefused(unittest.TestCase):
    def setUp(self):
        self.seen_by_b: list = []
        test = self

        class B(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _any(self):
                test.seen_by_b.append(
                    (self.command, self.headers.get("Authorization"))
                )
                body = b'{"jsonrpc":"2.0","id":1,"result":{}}'
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            do_GET = do_POST = _any

        self.b = ThreadingHTTPServer(("127.0.0.1", 0), B)
        b_port = self.b.server_port

        class A(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                self.send_response(302)
                self.send_header(
                    "Location", f"http://127.0.0.1:{b_port}/elsewhere"
                )
                self.send_header("Content-Length", "0")
                self.end_headers()

        self.a = ThreadingHTTPServer(("127.0.0.1", 0), A)
        for srv in (self.a, self.b):
            threading.Thread(target=srv.serve_forever, daemon=True).start()
            self.addCleanup(srv.server_close)
            self.addCleanup(srv.shutdown)
        self.url = f"http://127.0.0.1:{self.a.server_port}/mcp"

    def test_the_token_never_reaches_the_second_host(self):
        from yvsai.mcp import protocol as P
        from yvsai.mcp.transport import TransportError

        t = mcp_http.HttpTransport("srv", self.url, token="SECRET-TOKEN")
        with self.assertRaises(TransportError) as cm:
            t.send(P.request(1, "tools/list", {}), timeout=5)
        self.assertEqual(self.seen_by_b, [])
        self.assertIn("redirect", str(cm.exception).lower())
        self.assertIn("/elsewhere", str(cm.exception))

    def test_connect_reports_it_rather_than_hanging(self):
        from yvsai.mcp.client import MCPError

        c = Client("srv", mcp_http.HttpTransport("srv", self.url, token="T"))
        with self.assertRaises(MCPError) as cm:
            c.connect()
        self.assertIn("redirect", str(cm.exception).lower())
        self.assertEqual(self.seen_by_b, [])


class EscReachesAnHttpServerThatIsStillThinking(unittest.TestCase):
    """The other transport blocks in a socket, not in a queue."""

    @classmethod
    def setUpClass(cls):
        held = threading.Event()

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a):
                pass

            def do_POST(self):
                n = int(self.headers.get("Content-Length") or 0)
                self.rfile.read(n)
                # Accepted and never answered: a server that is
                # thinking.
                held.set()
                self.connection.settimeout(10)
                try:
                    self.rfile.read(1)
                except OSError:
                    pass

        cls.held = held
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()
        cls.url = f"http://127.0.0.1:{cls.httpd.server_address[1]}/mcp"

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()

    def setUp(self):
        self.t = mcp_http.HttpTransport("stalls", self.url)
        self.t.start()
        self.addCleanup(self.t.close)
        self.held.clear()

    def _send(self):
        box: dict = {}

        def go():
            try:
                box["out"] = self.t.send(
                    P.request(1, "tools/call", {"name": "echo"}), timeout=60
                )
            except BaseException as e:  # noqa: BLE001
                box["e"] = e

        th = threading.Thread(target=go, daemon=True)
        th.start()
        return th, box

    def test_the_wait_ends_at_once(self):
        import time as _t

        from yvsai.mcp.transport import Transport

        th, box = self._send()
        self.assertTrue(self.held.wait(5.0), "the request never arrived")
        t0 = _t.monotonic()
        Transport.abort_inflight()
        th.join(5.0)
        self.assertFalse(th.is_alive(), "it was still blocked in the socket")
        self.assertLess(_t.monotonic() - t0, 3.0)
        self.assertIn("e", box, "it returned a result after a stop")

    def test_it_reads_as_a_stop_and_not_as_a_broken_server(self):
        """`explain`-shaped wording one module over."""
        from yvsai.mcp.transport import Stopped, Transport

        th, box = self._send()
        self.assertTrue(self.held.wait(5.0))
        Transport.abort_inflight()
        th.join(5.0)
        self.assertIsInstance(box.get("e"), Stopped)

    def test_a_request_nobody_stopped_is_not_refused(self):
        """The control."""
        from yvsai.mcp.transport import Stopped, Transport

        th, _box = self._send()
        self.assertTrue(self.held.wait(5.0))
        Transport.abort_inflight()
        th.join(5.0)
        self.t.resume()
        self.held.clear()
        th2, box2 = self._send()
        self.assertTrue(self.held.wait(5.0), "the second request never went")
        self.assertNotIsInstance(box2.get("e"), Stopped)
        Transport.abort_inflight()
        th2.join(5.0)
