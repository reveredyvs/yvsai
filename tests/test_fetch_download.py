"""`fetching.download`: a file through the same door a page goes through."""

from __future__ import annotations

import hashlib
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from yvsai.core import fetching

BIG = fetching.MAX_BYTES + 1_000_000


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):  # quiet
        pass

    def do_GET(self):
        if self.path == "/hop":
            self.send_response(302)
            self.send_header("Location", "/big")
            self.end_headers()
            return
        if self.path == "/big":
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Length", str(BIG))
            self.end_headers()
            chunk = b"x" * 65536
            sent = 0
            try:
                while sent < BIG:
                    n = min(len(chunk), BIG - sent)
                    self.wfile.write(chunk[:n])
                    sent += n
            except (BrokenPipeError, ConnectionResetError):
                pass
            return
        self.send_response(404)
        self.end_headers()


class Download(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        cls.port = cls.httpd.server_address[1]
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()

    def url(self, path: str) -> str:
        return f"http://127.0.0.1:{self.port}{path}"

    def test_the_whole_file_arrives_past_the_page_cap(self):
        body = fetching.download(self.url("/big"))
        self.assertEqual(len(body), BIG)

    def test_the_page_fetch_still_caps(self):
        # The control: fetch() is unchanged, and this is why download()
        # is a second function rather than a bigger number.
        body, _ct, _final, _status = fetching.fetch(self.url("/big"))
        self.assertEqual(len(body), fetching.MAX_BYTES)

    def test_every_hop_is_asked(self):
        asked: list[str] = []
        body = fetching.download(
            self.url("/hop"), on_hop=lambda u: (asked.append(u), True)[1]
        )
        self.assertEqual(len(body), BIG)
        self.assertEqual(asked, [self.url("/hop"), self.url("/big")])

    def test_a_declined_hop_downloads_nothing(self):
        with self.assertRaises(PermissionError):
            fetching.download(
                self.url("/hop"), on_hop=lambda u: not u.endswith("/big")
            )

    def test_its_own_cap_is_an_error_not_a_truncation(self):
        # A file cut short is worse than one refused: a truncated
        # tarball hashes wrong and the message blames the pin. Over the
        # cap raises.
        with self.assertRaises(OSError):
            fetching.download(self.url("/big"), max_bytes=BIG - 1)

    def test_download_to_file_verifies_before_replacing(self):
        with tempfile.TemporaryDirectory() as d:
            dest = Path(d) / "model.gguf"
            want = hashlib.sha256(b"x" * BIG).hexdigest()
            got = fetching.download_to_file(
                self.url("/big"), dest, sha256=want, max_bytes=BIG
            )
            self.assertEqual(got, BIG)
            self.assertEqual(dest.stat().st_size, BIG)

    def test_download_to_file_bad_hash_leaves_no_target(self):
        with tempfile.TemporaryDirectory() as d:
            dest = Path(d) / "model.gguf"
            with self.assertRaises(OSError):
                fetching.download_to_file(
                    self.url("/big"), dest, sha256="0" * 64, max_bytes=BIG
                )
            self.assertFalse(dest.exists())
            self.assertFalse(dest.with_name(dest.name + ".part").exists())
