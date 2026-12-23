"""The JSON doors bound what an answer expands to, not only what arrives."""

from __future__ import annotations

import gzip
import http.server
import threading
import unittest
import zlib
from unittest import mock

from yvsai.core import fetching

# A JSON object, so the old door read it and handed it back whole.
_BIG = b'{"x": "' + b"a" * (20 * 1024 * 1024) + b'"}'


def _raw_deflate(data: bytes) -> bytes:
    c = zlib.compressobj(wbits=-zlib.MAX_WBITS)
    return c.compress(data) + c.flush()


_ANSWERS = {
    "/bomb-gzip": (gzip.compress(_BIG), "gzip"),
    "/bomb-deflate": (zlib.compress(_BIG), "deflate"),
    "/bomb-raw": (_raw_deflate(_BIG), "deflate"),
    "/small-gzip": (gzip.compress(b'{"ok": true}'), "gzip"),
    "/small-raw": (_raw_deflate(b'{"ok": true}'), "deflate"),
    "/members": (gzip.compress(b'{"ok": ') + gzip.compress(b"true}"), "gzip"),
    "/cut": (gzip.compress(b'{"ok": true}')[:-12], "gzip"),
}


class _Server:
    def __init__(self):
        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):  # noqa: N802
                self.do_POST()

            def do_POST(self):  # noqa: N802
                n = int(self.headers.get("Content-Length") or 0)
                self.rfile.read(n)
                body, enc = _ANSWERS[self.path]
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Encoding", enc)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def url(self, path: str) -> str:
        return f"http://127.0.0.1:{self.port}{path}"

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


class TheAnswerIsBoundedAsItExpands(unittest.TestCase):
    def setUp(self):
        self.srv = _Server()
        self.addCleanup(self.srv.close)

    def test_a_bomb_is_refused_by_either_door(self):
        for path in ("/bomb-gzip", "/bomb-deflate", "/bomb-raw"):
            self.assertLess(len(_ANSWERS[path][0]), fetching.MAX_BYTES)
            for door in ("post", "get"):
                with self.subTest(path=path, door=door):
                    with self.assertRaises(OSError) as e:
                        if door == "post":
                            fetching._post_json(self.srv.url(path), {}, 10)
                        else:
                            fetching._get_json(self.srv.url(path), 10)
                    self.assertIn("expands past", str(e.exception))

    def test_the_cap_is_on_what_it_expands_to(self):
        """The control on the bound itself: an answer that fits under a cap set
        above it is read, the same answer over one is not."""
        with mock.patch.object(fetching, "JSON_EXPANDED", 64):
            self.assertEqual(
                fetching._get_json(self.srv.url("/small-gzip"), 5),
                {"ok": True},
            )
        with mock.patch.object(fetching, "JSON_EXPANDED", 8):
            with self.assertRaises(OSError):
                fetching._get_json(self.srv.url("/small-gzip"), 5)

    def test_a_compressed_answer_is_still_read(self):
        for path in ("/small-gzip", "/small-raw", "/members"):
            with self.subTest(path=path):
                self.assertEqual(
                    fetching._post_json(self.srv.url(path), {}, 5),
                    {"ok": True},
                )

    def test_a_stream_cut_short_is_refused(self):
        with self.assertRaises(OSError):
            fetching._post_json(self.srv.url("/cut"), {}, 5)


if __name__ == "__main__":
    unittest.main()
