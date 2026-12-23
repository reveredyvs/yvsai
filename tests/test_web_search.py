"""Searching the web, and what it must never claim."""

from __future__ import annotations

import sys
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.core import searching as S  # noqa: E402

PAGE = """
<table>
  <tr><td>1.</td><td>
    <a rel="nofollow" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fa.example%2Fone&amp;rut=x"
       class='result-link'>First &amp; Best</a></td></tr>
  <tr><td>&nbsp;</td><td class='result-snippet'>All about the first one.</td></tr>
  <tr><td>2.</td><td>
    <a rel="nofollow" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fb.example%2Ftwo"
       class='result-link'>Second</a></td></tr>
  <tr><td>&nbsp;</td><td class='result-snippet'>And the second.</td></tr>
</table>
<form class="next_form" action="/lite/" method="post">
  <input type="hidden" name="q" value="cats">
  <input type="hidden" name="s" value="10">
  <input type="hidden" name="vqd" value="abc123">
</form>
"""


class ReadingAResultsPage(unittest.TestCase):
    def test_it_finds_every_result(self):
        self.assertEqual(len(S.parse(PAGE)), 2)

    def test_titles_are_unescaped_and_stripped_of_tags(self):
        self.assertEqual(S.parse(PAGE)[0].title, "First & Best")

    def test_the_redirect_is_unwrapped(self):
        """Handing back duckduckgo.com/l/?uddg=… makes every result look like
        the same host to a gate that asks per host."""
        self.assertEqual(S.parse(PAGE)[0].url, "https://a.example/one")

    def test_snippets_land_on_the_right_result(self):
        rows = S.parse(PAGE)
        self.assertEqual(rows[0].snippet, "All about the first one.")
        self.assertEqual(rows[1].snippet, "And the second.")

    def test_a_result_with_no_snippet_does_not_borrow_the_next_one(self):
        page = PAGE.replace(
            "<tr><td>&nbsp;</td><td class='result-snippet'>All about the first one.</td></tr>",
            "",
        )
        rows = S.parse(page)
        self.assertEqual(rows[0].snippet, "")
        self.assertEqual(rows[1].snippet, "And the second.")

    def test_an_empty_page_parses_to_nothing_without_raising(self):
        self.assertEqual(S.parse(""), [])
        self.assertEqual(S.parse("<html></html>"), [])


class WalkingToTheNextPage(unittest.TestCase):
    def test_the_hidden_fields_come_out(self):
        f = S.next_fields(PAGE)
        self.assertEqual(f["q"], "cats")
        self.assertEqual(f["vqd"], "abc123")

    def test_the_last_page_has_no_form(self):
        self.assertEqual(S.next_fields(PAGE.split("<form")[0]), {})


class NothingFoundIsNeverTheAnswer(unittest.TestCase):
    def _search(self, pages, want=10):
        seq = list(pages)

        def fake(url, fields, timeout):
            return seq.pop(0) if seq else ""

        real = S._get
        S._get = fake
        try:
            return S.search("anything", want=want)
        finally:
            S._get = real

    def test_a_page_that_cannot_be_read_says_so(self):
        results, note = self._search(["<html>totally different now</html>"])
        self.assertEqual(results, [])
        self.assertIn("layout", note)
        self.assertNotIn("no results", note.lower())

    def test_a_block_page_says_that_instead(self):
        self.addCleanup(S.clear_cooldown)
        results, note = self._search([BLOCK])
        self.assertEqual(results, [])
        self.assertIn("refus", note)

    def test_a_good_page_has_no_note(self):
        results, note = self._search([PAGE])
        self.assertEqual(note, "")
        self.assertEqual(len(results), 2)

    def test_the_rendered_error_never_reads_as_an_empty_web(self):
        text = S.render("x", [], "the results page could not be read")
        self.assertTrue(text.startswith("error"))


BLOCK = """
<html><body><form id="challenge-form" action="//duckduckgo.com/anomaly.js">
<div class="anomaly-modal__box"><div class="anomaly-modal__title">
Unfortunately, bots use DuckDuckGo too.</div></div></form></body></html>
"""


def setUpModule():
    S.clear_cooldown()


class ABlockIsTheEnginesOwnPage(unittest.TestCase):
    def test_the_anomaly_page_is_a_block(self):
        self.assertTrue(S.looks_blocked(BLOCK))

    def test_results_that_mention_captchas_are_results(self):
        page = PAGE.replace(
            "All about the first one.",
            "Anomaly detection, CAPTCHA solving and unusual traffic: "
            "are you a robot?",
        )
        self.assertFalse(S.looks_blocked(page))

    def test_a_bare_word_is_not_a_block(self):
        self.assertFalse(S.looks_blocked("<html>please solve this CAPTCHA"))


class ABlockCoolsEverySearch(unittest.TestCase):
    """The block is a window held on the address, not per request."""

    def setUp(self):
        S.clear_cooldown()
        self.addCleanup(S.clear_cooldown)
        self.calls: list[str] = []
        self.seq: list[str] = []

        def fake(url, fields, timeout):
            self.calls.append(url or "next-page")
            return self.seq.pop(0) if self.seq else ""

        real = S._get
        S._get = fake
        self.addCleanup(setattr, S, "_get", real)

    def test_a_block_is_not_asked_again(self):
        self.seq = [BLOCK, PAGE]
        results, note = S.search("anything")
        self.assertEqual(results, [])
        # Said as what it is: a rate limit on this machine, which other
        # words do not lift; the move left is a fetch.
        self.assertIn("rate-limited", note)
        self.assertIn("not your query", note)
        self.assertIn("fetch", note)
        self.assertEqual(len(self.calls), 1, self.calls)

    def test_a_search_while_cooling_sends_nothing(self):
        self.seq = [BLOCK, PAGE]
        S.search("anything")
        results, note = S.search("something else")
        self.assertEqual(results, [])
        self.assertEqual(len(self.calls), 1, self.calls)
        self.assertIn("paused", note)
        self.assertRegex(note, r"\d+s")
        self.assertTrue(S.render("q", results, note).startswith("error"))

    def test_the_pause_is_shared_through_the_state_home(self):
        self.seq = [BLOCK]
        S.search("anything")
        stamp = S._cooldown_file()
        self.assertEqual(stamp, S.paths.search_cooldown_file())
        self.assertTrue(stamp.exists())

    def test_it_lifts_and_a_good_page_clears_it(self):
        self.seq = [BLOCK]
        S.search("anything")
        later = time.time() + S.COOLDOWN_FIRST_S + 1
        self.assertEqual(S.cooling(now=later), 0.0)
        S.clear_cooldown()
        self.seq = [PAGE]
        results, note = S.search("anything")
        self.assertEqual(len(results), 2)
        self.assertFalse(S._cooldown_file().exists())

    def test_a_block_straight_after_a_pause_doubles_it_to_a_ceiling(self):
        first = S.COOLDOWN_FIRST_S
        S._cool(now=1000.0)
        self.assertAlmostEqual(S.cooling(now=1000.0), first)
        S._cool(now=2000.0)
        self.assertAlmostEqual(S.cooling(now=2000.0), first * 2)
        for k in range(10):
            S._cool(now=3000.0 + k)
        self.assertAlmostEqual(S.cooling(now=3009.0), S.COOLDOWN_MAX_S)

    def test_a_broken_or_far_future_stamp_never_stops_search_for_long(self):
        f = S._cooldown_file()
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text("{not json")
        self.assertEqual(S.cooling(), 0.0)
        f.write_text('{"until": 1e12, "step": 60}')
        self.assertLessEqual(S.cooling(), S.COOLDOWN_MAX_S)

    def test_a_403_is_the_same_block_said_the_same_way(self):
        import urllib.error

        def forbidden(url, fields, timeout):
            self.calls.append(url)
            raise urllib.error.HTTPError(url, 403, "Forbidden", {}, None)

        S._get = forbidden
        results, note = S.search("anything")
        self.assertEqual(results, [])
        self.assertIn("rate-limited", note)
        self.assertGreater(S.cooling(), 0)

    def test_the_pause_is_said_as_a_rate_limit_too(self):
        self.seq = [BLOCK]
        S.search("anything")
        _results, note = S.search("other words")
        self.assertIn("rate-limited", note)
        self.assertIn("paused", note)

    def test_a_block_on_the_relaxed_query_is_still_said(self):
        empty = "<div class='no-results__container'>No results</div>"
        self.seq = [empty, BLOCK]
        results, note = S.search('"zq plorb"')
        self.assertEqual(results, [])
        self.assertIn("refus", note)


class TheToolReadsOnePage(unittest.TestCase):
    """Thirty read and fifteen shown by fit was three requests a search, and
    the later pages were the ones refused."""

    def test_ten_in_one_request(self):
        from yvsai.tools.search import WebSearch

        asked = []
        real = S.search

        def fake(q, want=10):
            asked.append(want)
            return [
                S.Result(f"T{i}", f"https://u/{i}", "") for i in range(want)
            ], ""

        S.search = fake
        self.addCleanup(setattr, S, "search", real)
        tool = WebSearch()
        tool.approval_hook = lambda what, why: "once"
        out = tool.run(query="x")
        self.assertEqual(asked, [S.PER_PAGE])
        self.assertNotIn("results read", out)
        self.assertFalse(hasattr(WebSearch, "rerank"))


class PagingStopsSensibly(unittest.TestCase):
    def _search(self, pages, want):
        seq = list(pages)

        def fake(url, fields, timeout):
            return seq.pop(0) if seq else "<html></html>"

        real = S._get
        S._get = fake
        try:
            return S.search("q", want=want)
        finally:
            S._get = real

    def test_one_page_is_enough_for_a_small_count(self):
        results, _ = self._search([PAGE], want=2)
        self.assertEqual(len(results), 2)

    def test_duplicates_across_pages_are_dropped(self):
        results, _ = self._search([PAGE, PAGE], want=10)
        self.assertEqual(len(results), 2, "the same page counted twice")

    def test_it_stops_when_a_page_adds_nothing(self):
        """How the end of the results announces itself."""
        results, note = self._search([PAGE, PAGE, PAGE], want=50)
        self.assertEqual(len(results), 2)
        self.assertEqual(note, "")

    def test_the_ceiling_holds(self):
        self.assertLessEqual(
            len(self._search([PAGE], want=9999)[0]), S.MAX_RESULTS
        )


class TheGateShowsTheQuery(unittest.TestCase):
    def _run(self, choice, **kw):
        from yvsai.tools.search import WebSearch

        t = WebSearch()
        shown = {}

        def hook(what, why):
            shown["what"] = what
            return choice

        t.approval_hook = hook
        real = S.search
        S.search = lambda q, want=10: ([S.Result("T", "https://u", "s")], "")
        try:
            return t.run(**kw), shown
        finally:
            S.search = real

    def test_the_words_are_what_is_approved(self):
        """The host never changes; the query is what leaves."""
        _out, shown = self._run("once", query="my secret project name")
        self.assertEqual(shown["what"], "my secret project name")

    def test_a_denial_does_not_search(self):
        out, _ = self._run("deny", query="x")
        self.assertNotIn("https://u", out)

    def test_an_unanswered_prompt_does_not_search(self):
        from yvsai.tools.permissions import UNANSWERED

        out, _ = self._run(UNANSWERED, query="x")
        self.assertNotIn("https://u", out)

    def test_and_is_not_reported_as_a_denial(self):
        from yvsai.tools.permissions import UNANSWERED

        out, _ = self._run(UNANSWERED, query="x")
        self.assertNotIn("had a reason", out)

    def test_a_yes_searches(self):
        out, _ = self._run("once", query="x")
        self.assertIn("https://u", out)

    def test_no_query_is_refused_before_anything_is_asked(self):
        from yvsai.tools.search import WebSearch

        t = WebSearch()
        t.approval_hook = lambda w, y: self.fail("it asked with no query")
        self.assertTrue(t.run(query="  ").startswith("error"))

    def test_headless_refuses_rather_than_searching(self):
        from yvsai.tools.search import WebSearch

        t = WebSearch()
        t.approval_hook = None
        self.assertTrue(t.run(query="x").startswith("BLOCKED"))


class YoloCoversIt(unittest.TestCase):
    """One switch, one meaning."""

    def setUp(self):
        from yvsai.tools import permissions

        self.was = permissions.approvals.session_yolo
        self.addCleanup(
            setattr, permissions.approvals, "session_yolo", self.was
        )

    def _tool(self):
        from yvsai.tools.search import WebSearch

        t = WebSearch()
        self.asked = []
        t.approval_hook = lambda q, why="": (self.asked.append(q), "deny")[1]
        return t

    def test_yolo_does_not_ask(self):
        from yvsai.tools import permissions

        permissions.approvals.session_yolo = True
        t = self._tool()
        t.run(query="does not matter")
        self.assertEqual(self.asked, [])

    def test_without_yolo_it_still_asks(self):
        from yvsai.tools import permissions

        permissions.approvals.session_yolo = False
        t = self._tool()
        out = t.run(query="something")
        self.assertEqual(len(self.asked), 1)
        self.assertTrue(out.startswith("BLOCKED"))

    def test_a_search_is_never_remembered(self):
        """Each one sends different words."""
        from yvsai.tools import permissions

        permissions.approvals.session_yolo = False
        self.assertFalse(
            permissions.approvals.check_tool("web_search", "something")
        )


if __name__ == "__main__":
    unittest.main()


NO_RESULTS = """
<html><body>
  <div class='no-results__container'>
    <span class='no-results'>
      <div class="no-results__message">
        <h1>No results found for <strong>&quot;nope nope nope&quot;</strong></h1>
      </div>
    </span>
  </div>
</body></html>
"""


class QuotesThatMatchNothing(unittest.TestCase):
    """The first search honours them; when it finds nothing, the quotes come
    off and it tries once more."""

    def _run(self, query, mapping, want=10):
        def fake(url, fields, timeout):
            for key, page in mapping.items():
                if key in (url or ""):
                    return page
            return ""

        real = S._get
        S._get = fake
        try:
            return S.search(query, want=want)
        finally:
            S._get = real

    def test_genuinely_empty_only_fires_on_the_no_results_page(self):
        self.assertTrue(S.genuinely_empty(NO_RESULTS))
        self.assertFalse(S.genuinely_empty("<html>totally different</html>"))
        self.assertFalse(S.genuinely_empty(PAGE))

    def test_a_quoted_query_that_matches_nothing_is_relaxed(self):
        results, note = self._run(
            '"nope nope nope"',
            {"%22nope": NO_RESULTS, "q=nope%20nope%20nope": PAGE},
        )
        self.assertEqual(len(results), 2)
        self.assertIn("drop the quotes", note)

    def test_relaxed_results_never_read_as_an_error_or_empty_web(self):
        results, note = self._run(
            '"nope nope nope"',
            {"%22nope": NO_RESULTS, "q=nope%20nope%20nope": PAGE},
        )
        text = S.render('"nope nope nope"', results, note)
        self.assertFalse(text.startswith("error"))
        self.assertIn("First", text)  # a real result survived into the view

    def test_a_genuine_zero_with_no_quotes_is_honest_not_a_fake_error(self):
        results, note = self._run("nope nope nope", {"q=nope": NO_RESULTS})
        self.assertEqual(results, [])
        self.assertEqual(note, "")  # not "layout changed": it really is zero
        self.assertEqual(
            S.render("nope nope nope", results, note),
            "nothing came back for 'nope nope nope'",
        )

    def test_a_broken_layout_is_still_a_layout_error(self):
        results, note = self._run(
            "anything", {"q=anything": "<html>totally different now</html>"}
        )
        self.assertEqual(results, [])
        self.assertIn("layout", note)

    def test_without_quotes_strips_and_tidies(self):
        self.assertEqual(S.without_quotes('"a b"'), "a b")
        self.assertEqual(S.without_quotes("no quotes here"), "no quotes here")
        self.assertEqual(S.without_quotes("  “smart”  "), "smart")


class TheBodyIsDecoded(unittest.TestCase):
    """Three queries on unrelated subjects."""

    def setUp(self):
        import gzip

        from yvsai.core import fetching

        self.calls = []
        test = self

        class _Resp:
            def __init__(self, raw, enc):
                self._raw, self.headers = raw, {"Content-Encoding": enc}

            def read(self):
                return self._raw

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        class _Opener:
            def open(self, req, timeout=None):
                test.calls.append(req)
                return _Resp(*test.answer)

        self.gzip = gzip
        self._real = fetching.opener
        fetching.opener = lambda *a, **kw: _Opener()
        self.addCleanup(setattr, fetching, "opener", self._real)

    def test_a_gzipped_results_page_is_read(self):
        self.answer = (self.gzip.compress(PAGE.encode()), "gzip")
        body = S._get(S.query_url("x"), None, 5.0)
        self.assertEqual(len(S.parse(body)), 2)

    def test_a_deflated_results_page_is_read(self):
        import zlib

        self.answer = (zlib.compress(PAGE.encode()), "deflate")
        body = S._get(S.query_url("x"), None, 5.0)
        self.assertEqual(len(S.parse(body)), 2)

    def test_an_identity_body_is_untouched(self):
        self.answer = (PAGE.encode(), "")
        body = S._get(S.query_url("x"), None, 5.0)
        self.assertEqual(len(S.parse(body)), 2)


class EscReachesASearchInFlight(unittest.TestCase):
    """The reader that borrows another's headers borrows its obligations."""

    @classmethod
    def setUpClass(cls):
        import threading
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

        cls.arrived = threading.Event()

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a):
                pass

            def do_GET(self):
                cls.arrived.set()
                self.send_response(200)
                self.send_header("Content-Type", "text/html")
                self.send_header("Content-Length", "600")
                self.end_headers()
                try:
                    import time as _t

                    for _ in range(600):
                        self.wfile.write(b"x")
                        self.wfile.flush()
                        _t.sleep(0.1)
                except OSError:
                    pass

        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()
        cls.url = f"http://127.0.0.1:{cls.httpd.server_address[1]}/lite"

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()

    def setUp(self):
        from yvsai.core import fetching

        self.f = fetching
        fetching.resume()
        self.addCleanup(fetching.resume)
        self.arrived.clear()

    def test_a_search_in_flight_stops_at_once(self):
        import threading
        import time as _t

        box: dict = {}

        def go():
            try:
                box["out"] = S._get(self.url, None, 30.0)
            except BaseException as e:  # noqa: BLE001
                box["e"] = e

        t = threading.Thread(target=go, daemon=True)
        t.start()
        self.assertTrue(self.arrived.wait(5.0), "the request never arrived")
        t0 = _t.monotonic()
        self.f.abort_live()
        t.join(5.0)
        self.assertFalse(t.is_alive(), "it was still blocked in the socket")
        self.assertLess(_t.monotonic() - t0, 3.0)
        self.assertIn("e", box, "it returned a page after a stop")

    def test_a_search_nobody_stopped_still_reads(self):
        """The control, and it is the whole of why this is not just a flag: a
        reader that refused whenever it could not prove nobody had pressed
        anything would break every search there is."""
        import threading

        done = threading.Event()
        box: dict = {}

        def go():
            try:
                box["out"] = S._get(self.url, None, 30.0)
            except BaseException as e:  # noqa: BLE001
                box["e"] = e
            finally:
                done.set()

        threading.Thread(target=go, daemon=True).start()
        self.assertTrue(self.arrived.wait(5.0))
        self.assertFalse(done.is_set(), "it gave up with nobody stopping it")
        self.f.abort_live()  # tidy up; the body takes a minute otherwise
        done.wait(5.0)


class ASearchHasAWall(unittest.TestCase):
    """The results reader had no clock of its own: the socket timeout is per
    operation, so a results page arriving a byte at a time held the turn the
    way Amazon held a fetch."""

    def setUp(self):
        import time as _t

        from yvsai.core import fetching

        test = self

        class _Resp:
            headers = {"Content-Encoding": ""}
            closed = False

            def read(self):
                _t.sleep(5)
                return b"<html></html>"

            def close(self):
                test.closed = True

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        class _Opener:
            def open(self, req, timeout=None):
                return _Resp()

        self.closed = False
        fetching.resume()
        real_opener, real_wall = fetching.opener, fetching.DEADLINE_S
        fetching.opener = lambda *a, **kw: _Opener()
        fetching.DEADLINE_S = 0.3
        self.addCleanup(setattr, fetching, "opener", real_opener)
        self.addCleanup(setattr, fetching, "DEADLINE_S", real_wall)

    def test_a_trickling_results_page_is_given_up_in_time(self):
        import time as _t

        t0 = _t.monotonic()
        with self.assertRaises(TimeoutError) as cm:
            S._get(S.query_url("x"), None, 5.0)
        self.assertLess(_t.monotonic() - t0, 2.0)
        self.assertIn("0.3", str(cm.exception))
        self.assertTrue(self.closed)

    def test_the_tool_reports_it_as_an_error_not_as_no_results(self):
        from yvsai.tools.search import WebSearch

        tool = WebSearch()
        tool.approval_hook = lambda *a, **k: "once"
        out = tool.run(query="anything")
        self.assertTrue(out.startswith("error:"), out)
        self.assertIn("answer", out)


class ARefusalIsNotTheModelsFailure(unittest.TestCase):
    """Three refusals in a row read as three failed calls, and the advisor
    nudge told the model to consult it about a rate limit."""

    def test_a_search_refusal_is_the_engines(self):
        from yvsai.core import harness

        self.assertTrue(
            harness.not_the_models("error: " + S.BLOCKED_NOTE + " (q)")
        )
        self.assertTrue(
            harness.not_the_models("error: " + S.cooling_note(30.0))
        )
        self.assertFalse(harness.not_the_models("error: bad arguments"))

    def test_the_advisor_counts_only_the_models_failures(self):
        from yvsai.core import harness

        seen = {"web_search:a": 2, "bash:b": 1}
        self.assertEqual(harness.model_failures(seen, {"web_search:a"}), 1)
        self.assertEqual(harness.model_failures(seen, set()), 3)
