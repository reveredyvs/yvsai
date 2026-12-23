"""A URL a user can paste is a URL this tool can fetch."""

from __future__ import annotations

import sys
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.core import fetching  # noqa: E402

# What the server saw, per test.
SEEN: list[str] = []


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def do_GET(self):  # noqa: N802
        SEEN.append(self.path)
        if self.path.startswith("/redirect"):
            body = b""
            self.send_response(302)
            self.send_header(
                "Location", "/wiki/執事".encode().decode("latin-1")
            )
            self.send_header("Content-Length", "0")
            self.end_headers()
            self.wfile.write(body)
            return
        body = b"<html><body><p>arrived</p></body></html>"
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):  # noqa: D102
        pass


class TheWireFormOfAnAddress(unittest.TestCase):
    """`wire_url` alone: no socket, no server, one string in and out."""

    def test_a_non_ascii_path_is_percent_encoded(self):
        self.assertEqual(
            fetching.wire_url("https://ja.wikipedia.org/wiki/執事"),
            "https://ja.wikipedia.org/wiki/%E5%9F%B7%E4%BA%8B",
        )

    def test_a_non_ascii_query_is_percent_encoded(self):
        self.assertEqual(
            fetching.wire_url("https://example.com/s?q=café&n=1"),
            "https://example.com/s?q=caf%C3%A9&n=1",
        )

    def test_an_already_encoded_address_is_untouched(self):
        # The whole reason only what cannot go on the wire is touched
        url = "https://ja.wikipedia.org/wiki/%E5%9F%B7%E4%BA%8B?a=b%20c"
        self.assertEqual(fetching.wire_url(url), url)

    def test_an_ascii_address_is_returned_as_it_came(self):
        # The control. Nothing normalises, nothing reorders, nothing
        # drops a trailing slash.
        for url in (
            "https://example.com",
            "https://example.com/",
            "http://user:pw@example.com:8080/a/b?c=d&e=f#g",
            "https://example.com/a+b/~x!y*z'()/;p=1",
        ):
            self.assertEqual(fetching.wire_url(url), url)

    def test_a_non_ascii_host_becomes_punycode(self):
        # A different exception from the path's, and one layer lower:
        # `'☃.net'` cannot be encoded latin-1 for the Host header.
        self.assertEqual(
            fetching.wire_url("https://☃.net/x"), "https://xn--n3h.net/x"
        )

    def test_a_host_idna_will_not_take_is_left_alone(self):
        # IDNA refuses an empty label and a label over 63 characters.
        long = "ü" * 200
        self.assertIn(long, fetching.wire_url(f"https://{long}.net/"))

    def test_a_space_is_encoded(self):
        self.assertEqual(
            fetching.wire_url("https://example.com/a b"),
            "https://example.com/a%20b",
        )

    def test_rubbish_is_handed_back_rather_than_raising(self):
        self.assertEqual(fetching.wire_url(""), "")


class TheRequestActuallyGoesOut(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        cls.port = cls.httpd.server_address[1]
        cls.t = threading.Thread(target=cls.httpd.serve_forever, daemon=True)
        cls.t.start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()

    def setUp(self):
        SEEN.clear()

    def base(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def test_a_unicode_path_reaches_the_server_encoded(self):
        body, _ct, seen, status = fetching.fetch(
            f"{self.base()}/wiki/執事", on_hop=lambda _u: True
        )
        self.assertEqual(status, 200)
        self.assertIn(b"arrived", body)
        self.assertEqual(SEEN, ["/wiki/%E5%9F%B7%E4%BA%8B"])
        self.assertEqual(seen, f"{self.base()}/wiki/執事")

    def test_a_redirect_to_raw_utf8_lands_where_it_points(self):
        hops: list[str] = []

        def on_hop(u):
            hops.append(u)
            return True

        _body, _ct, seen, status = fetching.fetch(
            f"{self.base()}/redirect", on_hop=on_hop
        )
        self.assertEqual(status, 200)
        self.assertEqual(SEEN[-1], "/wiki/%E5%9F%B7%E4%BA%8B")
        self.assertTrue(seen.endswith("/wiki/執事"), seen)
        self.assertEqual(len(hops), 2)
        self.assertTrue(hops[1].endswith("/wiki/執事"), hops[1])


if __name__ == "__main__":
    unittest.main()
