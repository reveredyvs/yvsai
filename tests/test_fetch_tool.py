"""The fetch tool, against a real socket."""

from __future__ import annotations

import sys
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.tools.fetch import Fetch  # noqa: E402
from yvsai.tools.permissions import DENIAL_MESSAGE, approvals  # noqa: E402

PAGE = b"""<!doctype html><html><head><title>A Page</title></head><body>
<nav><a href="/x">nav link</a></nav>
<article><h1>A Page</h1>
<p>The body of the article, long enough that the extractor keeps it rather
than deciding the navigation was the interesting part of this document.</p>
<p><a href="/relative">a relative link</a></p></article>
<footer>All rights reserved</footer></body></html>"""


class _H(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def _send(self, code, body, ctype, extra=None):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == "/page":
            self._send(200, PAGE, "text/html; charset=utf-8")
        elif self.path == "/json":
            self._send(200, b'{"b":2,"a":1}', "application/json")
        elif self.path == "/binary":
            self._send(200, bytes(range(256)) * 8, "application/octet-stream")
        elif self.path == "/redirect":
            self._send(302, b"", "text/plain", {"Location": "/page"})
        elif self.path == "/loop":
            self._send(302, b"", "text/plain", {"Location": "/loop"})
        elif self.path == "/trickle":
            # A body that never stops arriving slowly: one byte
            # every tenth of a second, under a Content-Length it
            # will take a minute to reach.
            import time as _t

            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
            self.send_header("Content-Length", "600")
            self.end_headers()
            try:
                for _ in range(600):
                    self.wfile.write(b"x")
                    self.wfile.flush()
                    _t.sleep(0.1)
            except (BrokenPipeError, ConnectionResetError):
                pass
        elif self.path == "/dripheaders":
            # Headers that ARRIVE, one line every four tenths of a
            # second, for four seconds
            import time as _t

            self.wfile.write(b"HTTP/1.1 200 OK\r\n")
            self.wfile.flush()
            try:
                for i in range(10):
                    _t.sleep(0.4)
                    self.wfile.write(f"X-Drip-{i}: {i}\r\n".encode())
                    self.wfile.flush()
                self.wfile.write(
                    b"Content-Type: text/html\r\nContent-Length: "
                    + str(len(PAGE)).encode()
                    + b"\r\n\r\n"
                    + PAGE
                )
                self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError):
                pass
        else:
            self._send(404, b"nope", "text/plain")


class FetchTool(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), _H)
        cls.port = cls.httpd.server_address[1]
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.port}"

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()

    def setUp(self):
        self.asked = []
        self.tool = Fetch()
        approvals._tool_session.clear()
        approvals._tool_permanent.clear()
        self.addCleanup(approvals._tool_session.clear)

    def _approve(self, choice="once"):
        def hook(target, description):
            self.asked.append(description)
            return choice

        self.tool.approval_hook = hook

    # -- the gate ---------------------------------------------------------

    def test_it_asks_before_fetching(self):
        self._approve()
        self.tool.run(url=f"{self.base}/page")
        self.assertEqual(len(self.asked), 1)

    def test_the_prompt_says_the_address_is_loopback(self):
        self._approve()
        self.tool.run(url=f"{self.base}/page")
        self.assertIn("loopback", self.asked[0])

    def test_denying_returns_the_denial_and_fetches_nothing(self):
        self._approve("deny")
        out = self.tool.run(url=f"{self.base}/page")
        self.assertEqual(out, DENIAL_MESSAGE)

    def test_approving_the_host_stops_it_asking_again(self):
        self._approve("session")
        self.tool.run(url=f"{self.base}/page")
        self.tool.run(url=f"{self.base}/json")
        self.assertEqual(len(self.asked), 1, "a second page on the same host")

    def test_a_redirect_asks_again(self):
        """The approval was for /redirect."""
        self._approve("once")
        out = self.tool.run(url=f"{self.base}/redirect")
        self.assertEqual(len(self.asked), 2)
        self.assertIn("A Page", out)

    def test_a_redirect_loop_gives_up(self):
        self._approve("session")
        out = self.tool.run(url=f"{self.base}/loop")
        self.assertIn("redirect", out.lower())

    # -- what comes back --------------------------------------------------

    def test_html_comes_back_as_markdown(self):
        self._approve("session")
        out = self.tool.run(url=f"{self.base}/page")
        self.assertIn("# A Page", out)
        self.assertIn("body of the article", out)
        self.assertNotIn("All rights reserved", out)
        self.assertNotIn("<p>", out)

    def test_relative_links_are_made_absolute(self):
        self._approve("session")
        out = self.tool.run(url=f"{self.base}/page")
        self.assertIn(f"{self.base}/relative", out)

    def test_json_is_pretty_printed(self):
        self._approve("session")
        out = self.tool.run(url=f"{self.base}/json")
        self.assertIn('"a"', out)

    def test_binary_is_refused_by_type(self):
        self._approve("session")
        out = self.tool.run(url=f"{self.base}/binary")
        self.assertIn("refused", out)
        self.assertIn("octet-stream", out)

    def test_a_404_is_an_error_not_a_crash(self):
        self._approve("session")
        out = self.tool.run(url=f"{self.base}/missing")
        self.assertIn("error", out.lower())

    def test_no_url_is_an_error(self):
        self.assertIn("required", self.tool.run(url=""))

    def test_a_forbidden_scheme_never_reaches_the_hook(self):
        self._approve()
        out = self.tool.run(url="file:///etc/passwd")
        self.assertTrue(out.startswith("BLOCKED"))
        self.assertEqual(self.asked, [], "must not offer to approve file://")

    def test_the_transcript_summary_is_shorter_than_the_page(self):
        self._approve("session")
        out = self.tool.run(url=f"{self.base}/page")
        self.assertLessEqual(len(self.tool.summarize(out)), len(out))


if __name__ == "__main__":
    unittest.main()


class ItIsActuallyRegistered(unittest.TestCase):
    """A tool nothing registers is a tool the model never sees."""

    def test_fetch_is_in_the_builtin_list(self):
        from yvsai.tools.builtin import BUILTIN_TOOLS

        self.assertIn("fetch", {t.name for t in BUILTIN_TOOLS})

    def test_every_builtin_is_registered_exactly_once(self):
        from yvsai.tools.builtin import BUILTIN_TOOLS

        names = [t.name for t in BUILTIN_TOOLS]
        self.assertEqual(len(names), len(set(names)))

    def test_its_schema_is_well_formed(self):
        from yvsai.tools.builtin import BUILTIN_TOOLS

        fetch = next(t for t in BUILTIN_TOOLS if t.name == "fetch")
        fn = fetch.schema()["function"]
        self.assertIn("url", fn["parameters"]["properties"])
        self.assertEqual(fn["parameters"]["required"], ["url"])


class YoloCoversFetchToo(unittest.TestCase):
    def setUp(self):
        self.tool = Fetch()
        self.tool.approval_hook = lambda target, desc: (_ for _ in ()).throw(
            AssertionError("should not have asked")
        )
        approvals.session_yolo = True
        self.addCleanup(setattr, approvals, "session_yolo", False)

    def test_a_public_fetch_does_not_ask(self):
        from yvsai.core import fetching

        v = fetching.check_url("https://example.com")
        self.assertEqual(v.verdict, "ask")
        self.assertTrue(approvals.check_tool("fetch", "example.com"))

    def test_a_loopback_fetch_does_not_ask_either(self):
        self.assertTrue(approvals.check_tool("fetch", "127.0.0.1"))

    def test_but_a_forbidden_scheme_is_still_refused(self):
        """A refusal is not a prompt, so there is nothing for yolo to skip."""
        out = self.tool.run(url="file:///etc/passwd")
        self.assertTrue(out.startswith("BLOCKED"))


class WhatAFetchSaysOnScreen(unittest.TestCase):
    """The status code and the size on the row, and nothing else; the page's
    head behind its fold, as every tool's body is."""

    @classmethod
    def setUpClass(cls):
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), _H)
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.httpd.server_address[1]}"

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()

    def setUp(self):
        self.tool = Fetch()
        approvals._tool_session.clear()
        approvals.session_yolo = True
        self.addCleanup(setattr, approvals, "session_yolo", False)
        self.addCleanup(approvals._tool_session.clear)

    def view(self, path: str):
        url = f"{self.base}{path}"
        out = self.tool.run(url=url)
        return out, self.tool.view({"url": url}, out)

    def test_a_page_that_arrived_says_so_and_how_big(self):
        _out, v = self.view("/page")
        self.assertIn("200", v["summary"])
        self.assertTrue(
            "kB" in v["summary"] or "B" in v["summary"], v["summary"]
        )

    def test_a_missing_page_says_the_code(self):
        _out, v = self.view("/nowhere")
        self.assertIn("404", v["summary"])

    def test_the_page_itself_is_not_the_summary(self):
        _out, v = self.view("/page")
        self.assertNotIn("#", v["summary"])
        self.assertFalse(v.get("keep_body"))
        self.assertIn("A Page", " ".join(v.get("items") or []))

    def test_a_redirect_still_reports_the_code_it_ended_on(self):
        _out, v = self.view("/redirect")
        self.assertIn("200", v["summary"])

    def test_a_refusal_is_not_dressed_up_as_a_status(self):
        out = self.tool.run(url="file:///etc/passwd")
        self.assertIsNone(self.tool.view({"url": "file:///etc/passwd"}, out))


class AFetchHasADeadline(unittest.TestCase):
    """`timeout` is urllib's, per socket operation, and a server that sends a
    byte every second never trips it."""

    @classmethod
    def setUpClass(cls):
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), _H)
        cls.port = cls.httpd.server_address[1]
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.port}"

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()

    def test_a_trickling_body_is_cut_off_at_the_deadline(self):
        import time as _t

        from yvsai.core import fetching

        t0 = _t.monotonic()
        with self.assertRaises(TimeoutError) as cm:
            fetching.fetch(f"{self.base}/trickle", timeout=5, deadline=1.0)
        self.assertLess(_t.monotonic() - t0, 3.0)
        self.assertIn("1", str(cm.exception))

    def test_dripping_headers_are_cut_off_at_the_deadline_too(self):
        """The deadline has to reach the open phase, not just the body."""
        import time as _t

        from yvsai.core import fetching

        t0 = _t.monotonic()
        with self.assertRaises(TimeoutError):
            fetching.fetch(
                f"{self.base}/dripheaders", timeout=10, deadline=1.0
            )
        self.assertLess(_t.monotonic() - t0, 2.5)

    def test_the_tool_reports_it_as_a_timeout(self):
        from yvsai.core import fetching

        real = fetching.DEADLINE_S
        fetching.DEADLINE_S = 1.0
        self.addCleanup(setattr, fetching, "DEADLINE_S", real)
        tool = Fetch()
        tool.approval_hook = lambda target, desc: "once"
        approvals._tool_session.clear()
        out = tool.run(url=f"{self.base}/trickle")
        self.assertTrue(out.startswith("error"), out[:80])
        self.assertIn("in time", out)

    def test_the_default_deadline_is_short_enough_to_wait_for(self):
        from yvsai.core import fetching

        self.assertEqual(fetching.DEADLINE_S, 60)


class EscReachesAFetchInFlight(unittest.TestCase):
    """A fetch was not killable, and the deadline is not an answer."""

    @classmethod
    def setUpClass(cls):
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), _H)
        cls.port = cls.httpd.server_address[1]
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.port}"

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()

    def setUp(self):
        from yvsai.core import fetching

        self.f = fetching
        fetching.resume()
        self.addCleanup(fetching.resume)

    def _fetch(self, path, **kw):
        """Run a fetch on its own thread; returns (thread, box)."""
        box: dict = {}

        def go():
            try:
                box["out"] = self.f.fetch(f"{self.base}{path}", **kw)
            except BaseException as e:  # noqa: BLE001
                box["e"] = e

        t = threading.Thread(target=go, daemon=True)
        t.start()
        return t, box

    def test_a_body_still_arriving_is_cut_off_by_the_key(self):
        import time as _t

        t, box = self._fetch("/trickle", timeout=30, deadline=30.0)
        # Wait for the socket to exist rather than sleeping a guess:
        # the press this is about lands while the body is coming in.
        deadline = _t.monotonic() + 5.0
        while not self.f.live() and _t.monotonic() < deadline:
            _t.sleep(0.01)
        self.assertTrue(self.f.live(), "no connection was ever published")
        t0 = _t.monotonic()
        self.f.abort_live()
        t.join(5.0)
        self.assertFalse(t.is_alive(), "the read was still blocked")
        self.assertLess(_t.monotonic() - t0, 3.0)
        self.assertIn("e", box, "it returned a page after a stop")

    def test_a_stop_during_the_handshake_is_not_read_either(self):
        """The window with no socket in it."""
        real = self.f._publish

        def publish(conn):
            self.f.abort_live()  # the press, with the request already away
            real(conn)

        self.f._publish = publish
        self.addCleanup(setattr, self.f, "_publish", real)
        with self.assertRaises(OSError):
            self.f.fetch(f"{self.base}/page", timeout=5, deadline=5.0)

    def test_a_fetch_nobody_stopped_still_arrives(self):
        """The control, and it is the one that matters: a guard reading the
        weather rather than the flag would pass both tests above."""
        body, ctype, seen, status = self.f.fetch(
            f"{self.base}/page", timeout=5, deadline=5.0
        )
        self.assertEqual(status, 200)
        self.assertIn(b"A Page", body)

    def test_nothing_is_left_published_after_a_fetch(self):
        """A connection left in the set is one a later Esc would shut down on
        somebody else's behalf."""
        self.f.fetch(f"{self.base}/page", timeout=5, deadline=5.0)
        self.assertFalse(self.f.live())


class TheKeyIsWiredToIt(unittest.TestCase):
    """A kill switch nothing calls is not a kill switch."""

    def test_the_handler_aborts_a_fetch_and_the_next_turn_resumes(self):
        import inspect

        from yvsai.app import Repl

        stop = inspect.getsource(Repl._on_interrupt)
        self.assertIn("fetching.abort_live()", stop)
        start = inspect.getsource(Repl._submit)
        self.assertIn("fetching.resume()", start)
