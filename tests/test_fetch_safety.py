"""Where a model-callable fetcher is allowed to go."""

from __future__ import annotations

import socket
import sys
import unittest
from unittest import mock
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.core import fetching  # noqa: E402


def resolver(mapping):
    """A stand-in for getaddrinfo, so no test depends on real DNS."""

    def _resolve(host, *a, **k):
        if host not in mapping:
            raise socket.gaierror(f"unknown host {host!r}")
        return [(socket.AF_INET, None, None, "", (mapping[host], 80))]

    return _resolve


PUBLIC = resolver({"example.com": "93.184.216.34"})


class SchemesThatAreNeverAllowed(unittest.TestCase):
    def test_file_urls_are_refused_outright(self):
        v = fetching.check_url("file:///etc/passwd", resolve=PUBLIC)
        self.assertEqual(v.verdict, "refuse")
        self.assertIn("file", v.reason)

    def test_other_schemes_are_refused(self):
        for url in (
            "ftp://x.test/f",
            "gopher://x.test/1",
            "data:text/html,<b>hi",
            "javascript:alert(1)",
        ):
            with self.subTest(url=url):
                self.assertEqual(
                    fetching.check_url(url, resolve=PUBLIC).verdict, "refuse"
                )

    def test_a_refusal_cannot_be_approved(self):
        """Distinct from asking: there is no answer that makes file:// fine."""
        self.assertFalse(
            fetching.check_url("file:///x", resolve=PUBLIC).approvable
        )

    def test_nonsense_is_refused_rather_than_attempted(self):
        for url in ("", "   ", "notaurl", "http://"):
            with self.subTest(url=url):
                self.assertEqual(
                    fetching.check_url(url, resolve=PUBLIC).verdict, "refuse"
                )


class AddressesThatMustAskLoudly(unittest.TestCase):
    def _v(self, url, ip):
        host = url.split("//", 1)[1].split("/", 1)[0].split(":")[0]
        return fetching.check_url(url, resolve=resolver({host: ip}))

    def test_loopback_asks_and_says_why(self):
        v = self._v("http://localhost:8080/health", "127.0.0.1")
        self.assertEqual(v.verdict, "ask")
        self.assertIn("loopback", v.reason)
        self.assertTrue(v.approvable)

    def test_cloud_metadata_asks_and_says_why(self):
        v = self._v(
            "http://metadata.test/latest/meta-data/", "169.254.169.254"
        )
        self.assertEqual(v.verdict, "ask")
        self.assertIn("link-local", v.reason)

    def test_private_ranges_ask(self):
        for ip in ("192.168.1.1", "10.0.0.5", "172.16.4.4"):
            with self.subTest(ip=ip):
                v = self._v("http://router.test/admin", ip)
                self.assertEqual(v.verdict, "ask")
                self.assertIn("private", v.reason)

    def test_a_hostname_pointing_at_loopback_is_caught(self):
        """localhost.evil.com resolves wherever its owner likes."""
        v = self._v("http://localhost.evil.com/x", "127.0.0.1")
        self.assertIn("loopback", v.reason)

    def test_a_public_address_asks_without_a_scare(self):
        v = fetching.check_url("https://example.com/post", resolve=PUBLIC)
        self.assertEqual(v.verdict, "ask")
        self.assertEqual(v.reason, "")
        self.assertTrue(v.approvable)

    def test_a_name_that_does_not_resolve_is_refused(self):
        v = fetching.check_url("https://nope.invalid/x", resolve=PUBLIC)
        self.assertEqual(v.verdict, "refuse")


class RedirectsAreCheckedAgain(unittest.TestCase):
    def test_a_public_url_cannot_bounce_into_the_private_network(self):
        """The approval was for example.com."""
        res = resolver(
            {"example.com": "93.184.216.34", "inside.test": "169.254.169.254"}
        )
        first = fetching.check_url("https://example.com/x", resolve=res)
        self.assertEqual(first.reason, "")
        hop = fetching.check_url("http://inside.test/meta", resolve=res)
        self.assertIn("link-local", hop.reason)
        self.assertTrue(hop.approvable)

    def test_a_redirect_to_a_forbidden_scheme_is_refused(self):
        self.assertEqual(
            fetching.check_url("file:///etc/shadow", resolve=PUBLIC).verdict,
            "refuse",
        )


class AResolveThatHangsIsCutOff(unittest.TestCase):
    """The host lookup `check_url` does before the first hop sat outside the
    fetch deadline: a resolver that never answers held a fetch for as long as
    the OS let it."""

    def test_the_verdict_arrives_in_time_and_says_why(self):
        import socket
        import time as _t

        def hang(*_a, **_k):
            _t.sleep(5)
            return []

        real = fetching.RESOLVE_S
        fetching.RESOLVE_S = 0.2
        self.addCleanup(setattr, fetching, "RESOLVE_S", real)
        with mock.patch.object(socket, "getaddrinfo", hang):
            t0 = _t.monotonic()
            v = fetching.check_url("http://slow.test/")
        self.assertLess(_t.monotonic() - t0, 2.0)
        self.assertEqual(v.verdict, "refuse")
        self.assertIn("resolve", v.reason)


class DownloadsAreBounded(unittest.TestCase):
    def test_there_is_a_byte_cap(self):
        self.assertGreater(fetching.MAX_BYTES, 0)
        self.assertLessEqual(fetching.MAX_BYTES, 20_000_000)

    def test_there_is_a_redirect_cap(self):
        self.assertGreaterEqual(fetching.MAX_REDIRECTS, 1)
        self.assertLessEqual(fetching.MAX_REDIRECTS, 10)


if __name__ == "__main__":
    unittest.main()


class ItIdentifiesAsABrowser(unittest.TestCase):
    """Asked for, after a tool-shaped User-Agent got a tool-shaped welcome."""

    def test_the_default_looks_like_a_browser(self):
        ua = fetching.headers()["User-Agent"]
        self.assertIn("Mozilla/5.0", ua)
        self.assertNotIn("yvsai", ua.lower())

    def test_it_sends_what_a_browser_sends(self):
        h = fetching.headers()
        for key in (
            "Accept",
            "Accept-Language",
            "Sec-Fetch-Mode",
            "Upgrade-Insecure-Requests",
        ):
            with self.subTest(header=key):
                self.assertIn(key, h)

    def test_it_can_be_overridden(self):
        import os

        prev = os.environ.get("YVSAI_USER_AGENT")
        os.environ["YVSAI_USER_AGENT"] = "my-crawler/1.0"
        self.addCleanup(
            lambda: (
                os.environ.__setitem__("YVSAI_USER_AGENT", prev)
                if prev is not None
                else os.environ.pop("YVSAI_USER_AGENT", None)
            )
        )
        self.assertEqual(fetching.headers()["User-Agent"], "my-crawler/1.0")

    def test_it_carries_no_identity(self):
        """Anonymous: nothing here should say who is running it."""
        blob = " ".join(f"{k}: {v}" for k, v in fetching.headers().items())
        for leak in ("yvsai", "acmecorp", "exampleorg"):
            with self.subTest(leak=leak):
                self.assertNotIn(leak, blob.lower())
