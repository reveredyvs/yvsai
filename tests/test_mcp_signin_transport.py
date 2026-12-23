"""What a refusal over HTTP is, before anything signs in."""

from __future__ import annotations

import json
import sys
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.mcp import http as mcp_http  # noqa: E402
from yvsai.mcp import transport as T  # noqa: E402

INIT = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {"protocolVersion": "2025-06-18", "capabilities": {}},
}


def _answering(code: int, headers: dict, body: dict):
    class H(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *a):
            pass

        def do_POST(self):
            n = int(self.headers.get("Content-Length") or 0)
            self.rfile.read(n)
            raw = json.dumps(body).encode()
            self.send_response(code)
            for k, v in headers.items():
                self.send_header(k, v)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

    return H


class _Srv(unittest.TestCase):
    def serve(self, code, headers=None, body=None) -> mcp_http.HttpTransport:
        srv = ThreadingHTTPServer(
            ("127.0.0.1", 0), _answering(code, headers or {}, body or {})
        )
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        t = mcp_http.HttpTransport(
            "s", f"http://127.0.0.1:{srv.server_address[1]}/mcp"
        )
        t.start()
        return t


class A401CarriesItsChallenge(_Srv):
    def test_resource_metadata_and_scope(self):
        t = self.serve(
            401,
            {
                "WWW-Authenticate": 'Bearer resource_metadata="https://x.example'
                '/.well-known/oauth-protected-resource", scope="files:read files:write"'
            },
        )
        with self.assertRaises(T.CredentialsRefused) as cm:
            t.send(INIT, timeout=5)
        ch = cm.exception.challenge
        self.assertEqual(
            ch.resource_metadata,
            "https://x.example/.well-known/oauth-protected-resource",
        )
        self.assertEqual(ch.scope, "files:read files:write")

    def test_none_is_an_empty_challenge(self):
        t = self.serve(401)
        with self.assertRaises(T.CredentialsRefused) as cm:
            t.send(INIT, timeout=5)
        self.assertEqual(cm.exception.challenge.resource_metadata, "")


class A403IsNotASignIn(_Srv):
    def test_a_plain_forbidden_keeps_the_server_s_words(self):
        t = self.serve(403, body={"error": "this repository is archived"})
        with self.assertRaises(T.TransportError) as cm:
            t.send(INIT, timeout=5)
        self.assertNotIsInstance(cm.exception, T.CredentialsRefused)
        self.assertIn("this repository is archived", str(cm.exception))

    def test_insufficient_scope_is_its_own_type(self):
        t = self.serve(
            403,
            {
                "WWW-Authenticate": 'Bearer error="insufficient_scope", '
                'scope="files:write", resource_metadata="https://x.example/m"'
            },
        )
        with self.assertRaises(T.ScopeRefused) as cm:
            t.send(INIT, timeout=5)
        self.assertNotIsInstance(cm.exception, T.CredentialsRefused)
        self.assertEqual(cm.exception.challenge.scope, "files:write")


class TheChallengeIsParsedAsRfc6750Says(unittest.TestCase):
    def parse(self, header):
        from yvsai.mcp.transport import parse_challenge

        return parse_challenge(header)

    def test_quoted_and_bare_values_and_case(self):
        ch = self.parse('bearer Scope=read, error=invalid_token, realm="a,b"')
        self.assertEqual(ch.scope, "read")
        self.assertEqual(ch.error, "invalid_token")

    def test_another_scheme_is_not_read(self):
        ch = self.parse('Basic realm="x", scope="admin"')
        self.assertEqual(ch.scope, "")

    def test_a_bearer_after_another_scheme(self):
        ch = self.parse('Basic realm="x", Bearer scope="read"')
        self.assertEqual(ch.scope, "read")


if __name__ == "__main__":
    unittest.main()
