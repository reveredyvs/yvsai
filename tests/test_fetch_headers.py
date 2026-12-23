from __future__ import annotations

import gzip
import socket
import ssl
import sys
import unittest
import urllib.error
import zlib
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.core import fetching  # noqa: E402


class TheHeadersAreConsistent(unittest.TestCase):
    def test_it_asks_for_compression(self):
        self.assertIn("Accept-Encoding", fetching.headers())

    def test_it_asks_only_for_what_it_can_decode(self):
        # Brotli and zstd are not in the standard library. Advertising
        # them would be the same inconsistency the other way round.
        asked = fetching.headers()["Accept-Encoding"]
        for enc in ("br", "zstd"):
            self.assertNotIn(enc, asked, asked)
        self.assertIn("gzip", asked)

    def test_the_browser_headers_are_still_there(self):
        h = fetching.headers()
        for k in ("User-Agent", "Accept", "Accept-Language", "Sec-Fetch-Mode"):
            self.assertIn(k, h)


class TheIdentityIsOneRealBrowsersAreServed(unittest.TestCase):
    def test_it_is_not_the_chrome_string_w3_org_refuses(self):
        ua = fetching.headers()["User-Agent"]
        self.assertNotIn("Chrome", ua, ua)

    def test_it_is_a_browser_that_exists(self):
        ua = fetching.headers()["User-Agent"]
        self.assertIn("Firefox/", ua)
        self.assertIn("Gecko/", ua)

    def test_the_rest_of_the_set_matches_the_browser_it_claims(self):
        # An inconsistent header set is the cheapest bot tell there is,
        # and it is what the whole of this file is about
        h = fetching.headers()
        self.assertIn("q=0.5", h["Accept-Language"])
        self.assertIn("image/svg+xml", h["Accept"])
        for k in h:
            self.assertFalse(k.lower().startswith("sec-ch-ua"), k)

    def test_the_override_still_wins(self):
        # The control: YVSAI_USER_AGENT is the way out of all of this,
        # for a site that asks for a descriptive one.
        import os

        old = os.environ.get("YVSAI_USER_AGENT")
        os.environ["YVSAI_USER_AGENT"] = "yvsai/1.0 (+mail)"
        try:
            self.assertEqual(
                fetching.headers()["User-Agent"], "yvsai/1.0 (+mail)"
            )
        finally:
            if old is None:
                del os.environ["YVSAI_USER_AGENT"]
            else:
                os.environ["YVSAI_USER_AGENT"] = old


class CompressedBodiesAreDecoded(unittest.TestCase):
    """Urllib hands back the bytes as sent."""

    def test_gzip(self):
        raw = b"<html><body><p>hello</p></body></html>"
        self.assertEqual(fetching.decode_body(gzip.compress(raw), "gzip"), raw)

    def test_deflate(self):
        raw = b"some text"
        self.assertEqual(
            fetching.decode_body(zlib.compress(raw), "deflate"), raw
        )

    def test_raw_deflate_without_a_zlib_header(self):
        # Some servers send a bare deflate stream. zlib.decompress
        # refuses it without the -15 window
        co = zlib.compressobj(wbits=-15)
        raw = b"bare deflate"
        self.assertEqual(
            fetching.decode_body(co.compress(raw) + co.flush(), "deflate"),
            raw,
        )

    def test_an_unencoded_body_is_untouched(self):
        raw = b"plain"
        self.assertEqual(fetching.decode_body(raw, ""), raw)
        self.assertEqual(fetching.decode_body(raw, "identity"), raw)

    def test_a_broken_stream_is_returned_as_it_came(self):
        # Never raise on the way back: a body that will not decompress
        # is the reader's problem to describe
        self.assertEqual(
            fetching.decode_body(b"not gzip at all", "gzip"),
            b"not gzip at all",
        )


class AFailureSaysWhatItWas(unittest.TestCase):
    def test_a_reset_names_itself(self):
        got = fetching.explain(
            urllib.error.URLError(ConnectionResetError(104, "reset"))
        )
        self.assertNotIn("urlopen error", got)
        self.assertNotIn("Errno", got)
        # It has to say what to do, not only what happened: a reset is
        # usually a block, and the next move is a different source.
        self.assertIn("closed the connection", got.lower())
        self.assertIn("source", got.lower())

    def test_a_timeout_says_to_come_back(self):
        got = fetching.explain(urllib.error.URLError(TimeoutError()))
        self.assertIn("in time", got.lower())
        self.assertIn("try", got.lower())

    def test_dns_says_the_host_is_unknown(self):
        got = fetching.explain(
            urllib.error.URLError(socket.gaierror(-2, "Name or service"))
        )
        self.assertIn("host", got.lower())

    def test_tls_says_so(self):
        got = fetching.explain(urllib.error.URLError(ssl.SSLError("bad")))
        self.assertIn("tls", got.lower().replace("ssl", "tls"))

    def test_an_unknown_error_is_not_given_an_invented_cause(self):
        # The control, and the rule the whole function is under: naming
        # a cause it cannot know is the failure it exists to fix,
        # wearing the costume of the fix.
        got = fetching.explain(ValueError("something odd"))
        self.assertIn("something odd", got)
        for word in ("timed out", "reset", "dns"):
            self.assertNotIn(word, got.lower())

    def test_it_is_bounded(self):
        got = fetching.explain(ValueError("x" * 9000))
        self.assertLess(len(got), 400, len(got))


if __name__ == "__main__":
    unittest.main()
