"""Turning a fetched page into something worth putting in a prompt."""

from __future__ import annotations

import sys
import io
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.core import readable  # noqa: E402

ARTICLE = """
<!doctype html><html><head>
  <title>Why the cache is the design axis</title>
  <meta charset="utf-8">
</head><body>
  <nav><ul><li><a href="/">Home</a></li><li><a href="/about">About</a></li>
      <li><a href="/pricing">Pricing</a></li></ul></nav>
  <div class="cookie-banner">We value your privacy. Accept all cookies?</div>
  <article>
    <h1>Why the cache is the design axis</h1>
    <p>The prompt prefix is the thing you pay for on every single turn, and a
       cached prefix measured a hundred times faster than a cold one.</p>
    <h2>What that costs</h2>
    <p>Anything at the <em>front</em> of the prompt is a <strong>frozen
       snapshot</strong>. See <a href="https://example.com/spec">the spec</a>.</p>
    <ul><li>session start</li><li>a new conversation</li><li>an explicit edit</li></ul>
    <pre><code>make test</code></pre>
  </article>
  <aside class="sidebar"><h3>Related</h3><p>Ten tricks for faster prompts</p></aside>
  <footer><p>Copyright 2026. All rights reserved. Terms. Privacy.</p></footer>
</body></html>
"""


class ExtractionLeavesTheFurnitureBehind(unittest.TestCase):
    def setUp(self):
        self.title, self.md = readable.html_to_markdown(
            ARTICLE, "https://x.test/p"
        )

    def test_the_title_comes_from_the_page(self):
        self.assertIn("design axis", self.title)

    def test_the_article_body_survives(self):
        self.assertIn("cached prefix measured a hundred times faster", self.md)
        self.assertIn("session start", self.md)

    def test_the_navigation_is_gone(self):
        for junk in ("Pricing", "Accept all cookies"):
            with self.subTest(junk=junk):
                self.assertNotIn(junk, self.md)

    def test_the_footer_boilerplate_is_gone(self):
        self.assertNotIn("All rights reserved", self.md)

    def test_headings_become_headings(self):
        self.assertRegex(self.md, r"#+\s*Why the cache is the design axis")
        self.assertRegex(self.md, r"#+\s*What that costs")

    def test_emphasis_survives_as_markdown(self):
        self.assertIn("*front*", self.md)
        self.assertIn("**frozen", self.md)

    def test_a_list_becomes_a_list(self):
        self.assertRegex(self.md, r"[-*]\s+session start")

    def test_code_survives(self):
        self.assertIn("make test", self.md)

    def test_links_keep_their_target(self):
        self.assertIn("https://example.com/spec", self.md)

    def test_relative_links_are_resolved_against_the_page(self):
        title, md = readable.html_to_markdown(
            '<article><p><a href="/docs/x">doc</a> and '
            "some text long enough to be kept as content by the extractor, "
            "because a single link on its own is not an article.</p></article>",
            "https://x.test/blog/post",
        )
        self.assertIn("https://x.test/docs/x", md)

    def test_there_is_no_raw_html_left(self):
        for tag in ("<p>", "<div", "<script", "</a>"):
            with self.subTest(tag=tag):
                self.assertNotIn(tag, self.md)


class TablesSurvive(unittest.TestCase):
    """Readability drops tables."""

    PAGE = (
        "<!doctype html><html><head><title>Models</title></head><body>"
        "<nav><a href='/'>home</a></nav><main>"
        "<section><h1>Models</h1>"
        + "<p>Prices are per million tokens. "
        * 40
        + "</p></section>"
        "<section><h2>Model Details</h2><table>"
        "<tr><td>MODEL</td><td>flash</td><td>pro</td></tr>"
        "<tr><td>CONTEXT LENGTH</td><td>128K</td><td>128K</td></tr>"
        "<tr><td>OUTPUT</td><td>8K</td><td>64K</td></tr>"
        "</table></section>"
        "</main></body></html>"
    )

    def setUp(self):
        self.title, self.md = readable.html_to_markdown(
            self.PAGE, "https://x.test/p"
        )

    def test_the_table_content_is_not_lost(self):
        for cell in ("CONTEXT LENGTH", "128K", "flash", "pro"):
            with self.subTest(cell=cell):
                self.assertIn(cell, self.md)

    def test_it_is_rendered_as_a_markdown_table(self):
        self.assertIn("|", self.md)

    def test_the_prose_is_still_there_too(self):
        self.assertIn("per million tokens", self.md)

    def test_a_table_already_kept_is_not_duplicated(self):
        self.assertEqual(self.md.count("CONTEXT LENGTH"), 1)


class WhenExtractionCollapses(unittest.TestCase):
    """Readability is built for articles and scores by prose density."""

    CARDS = (
        "<!doctype html><html><head><title>Plans</title></head><body>"
        "<nav><a href='/'>home</a></nav>"
        "<main><h1>Plans</h1><p>Choose a package that fits.</p>"
        + "".join(
            f"<div class='tier'><h3>Plan {n}</h3><span>${n}0/month</span>"
            f"<ul><li>{n} seats</li><li>{n}00 requests</li></ul></div>"
            for n in range(1, 8)
        )
        + "</main><footer>All rights reserved</footer></body></html>"
    )

    def test_the_cards_are_not_thrown_away(self):
        title, md = readable.html_to_markdown(self.CARDS, "https://x.test/p")
        for probe in ("Plan 1", "Plan 7", "$70/month", "700 requests"):
            with self.subTest(probe=probe):
                self.assertIn(probe, md)

    def test_the_furniture_is_still_dropped_in_the_fallback(self):
        """Falling back must not mean giving up on cleaning."""
        title, md = readable.html_to_markdown(self.CARDS, "https://x.test/p")
        self.assertNotIn("All rights reserved", md)
        self.assertNotIn("home", md)

    def test_a_real_article_still_uses_the_extractor(self):
        """The fallback must not fire when readability did its job."""
        title, md = readable.html_to_markdown(ARTICLE, "https://x.test/p")
        self.assertNotIn("Ten tricks for faster prompts", md)
        self.assertNotIn("All rights reserved", md)


class ImagesDoNotBecomeNoise(unittest.TestCase):
    PAGE = (
        "<article><h1>T</h1>"
        "<p>Some prose long enough for the extractor to keep this as the "
        "article body rather than deciding it was furniture.</p>"
        "<img src=\"data:image/svg+xml,%3Csvg%20xmlns='http://www.w3.org/2000/"
        "svg'%3E%3C/svg%3E\" alt='logo'>"
        "<img src='/real.png' alt='a diagram'>"
        "</article>"
    )

    def setUp(self):
        self.title, self.md = readable.html_to_markdown(
            self.PAGE, "https://x.test/p"
        )

    def test_a_data_uri_image_is_dropped(self):
        self.assertNotIn("data:image", self.md)
        self.assertNotIn("base64", self.md)

    def test_a_real_image_keeps_its_alt_and_url(self):
        self.assertIn("a diagram", self.md)
        self.assertIn("https://x.test/real.png", self.md)


class APageThatSaidNothing(unittest.TestCase):
    """Some servers answer 200 with a JavaScript shell and no content."""

    SHELL = (
        "<!doctype html><html><head><title>Reddit</title></head><body>"
        "<script>" + "var x=1;" * 400 + "</script>"
        "<noscript>enable js</noscript></body></html>"
    )

    def test_it_says_the_page_could_not_be_read(self):
        out = readable.body_to_markdown(
            self.SHELL.encode(), "text/html", "https://x.test/p"
        )
        self.assertIn("no readable text", out.markdown.lower())

    def test_it_reports_what_it_saw(self):
        """The numbers are the evidence: a lot of markup, no text."""
        out = readable.body_to_markdown(
            self.SHELL.encode(), "text/html", "https://x.test/p"
        )
        self.assertIn("javascript", out.markdown.lower())

    def test_it_is_marked_refused_rather_than_returned_as_content(self):
        out = readable.body_to_markdown(
            self.SHELL.encode(), "text/html", "https://x.test/p"
        )
        self.assertTrue(out.refused)

    def test_a_genuinely_short_page_is_not_flagged(self):
        """A small page is not a blocked one."""
        out = readable.body_to_markdown(
            b"<html><body><article><p>Short but real.</p></article></body></html>",
            "text/html",
            "https://x.test/p",
        )
        self.assertFalse(out.refused)
        self.assertIn("Short but real", out.markdown)

    def test_a_normal_article_is_never_flagged(self):
        out = readable.body_to_markdown(
            ARTICLE.encode(), "text/html", "https://x.test/p"
        )
        self.assertFalse(out.refused)


class OtherContentTypes(unittest.TestCase):
    def test_json_comes_back_readable(self):
        out = readable.body_to_markdown(
            b'{"b":2,"a":[1,2]}', "application/json", "https://x.test/api"
        )
        self.assertIn('"a"', out.markdown)
        self.assertIn(
            "\n", out.markdown, "should be pretty-printed, not one line"
        )

    def test_broken_json_is_returned_as_text_rather_than_failing(self):
        out = readable.body_to_markdown(
            b"{not json", "application/json", "https://x.test/api"
        )
        self.assertIn("not json", out.markdown)

    def test_plain_text_is_left_alone(self):
        out = readable.body_to_markdown(
            b"just text\nwith lines", "text/plain", "https://x.test/f.txt"
        )
        self.assertIn("just text", out.markdown)

    def test_an_image_is_refused_by_type(self):
        out = readable.body_to_markdown(
            b"\x89PNG\r\n\x1a\n" + b"x" * 100,
            "image/png",
            "https://x.test/i.png",
        )
        self.assertIn("image/png", out.markdown)
        self.assertTrue(out.refused)

    def test_an_unknown_binary_is_refused_rather_than_pasted(self):
        out = readable.body_to_markdown(
            bytes(range(256)) * 4,
            "application/octet-stream",
            "https://x.test/b",
        )
        self.assertTrue(out.refused)


class OutputIsBounded(unittest.TestCase):
    def test_a_huge_page_is_cut_and_says_so(self):
        big = (
            "<article>" + ("<p>" + "word " * 200 + "</p>") * 400 + "</article>"
        )
        out = readable.body_to_markdown(
            big.encode(), "text/html", "https://x.test/big"
        )
        self.assertLessEqual(len(out.markdown), readable.MAX_CHARS + 200)
        self.assertTrue(out.truncated)
        self.assertIn("page", out.markdown.lower())
        self.assertIn("page=2", out.markdown)
        self.assertGreater(out.pages, 1)

    def test_a_small_page_is_not_marked_truncated(self):
        out = readable.body_to_markdown(
            ARTICLE.encode(), "text/html", "https://x.test/p"
        )
        self.assertFalse(out.truncated)

    def test_a_cut_ends_at_a_paragraph_boundary_not_mid_word(self):
        from yvsai.core import readable as R

        # A page just over the cap, with a clear paragraph break before
        # it.
        para = "word " * 200 + "\n\n"
        text = para * 300  # ~60k chars, well over MAX_CHARS
        cut, pages, truncated = R.bound(text)
        self.assertTrue(truncated)
        self.assertGreater(pages, 1)
        # The cut must not end mid-word: the content before the marker
        # should end at a paragraph boundary.
        body = cut.split("… page")[0]
        self.assertFalse(
            body.rstrip().endswith("wor"),
            f"cut ends mid-word: …{body[-40:]!r}",
        )
        self.assertLessEqual(len(cut), readable.MAX_CHARS + 200)
        self.assertGreater(len(body), readable.MAX_CHARS * 0.8, len(body))


class Encoding(unittest.TestCase):
    def test_a_declared_charset_is_honoured(self):
        body = (
            '<html><head><meta charset="iso-8859-1"></head><article><p>caf\xe9 '
            "and enough words after it to look like an article body</p></article></html>"
        )
        out = readable.body_to_markdown(
            body.encode("iso-8859-1"),
            "text/html; charset=iso-8859-1",
            "https://x.test/p",
        )
        self.assertIn("café", out.markdown)

    def test_undeclared_utf8_still_decodes(self):
        body = (
            "<article><p>café and enough words after it to look like an "
            "article body worth keeping</p></article>"
        )
        out = readable.body_to_markdown(
            body.encode("utf-8"), "text/html", "https://x.test/p"
        )
        self.assertIn("café", out.markdown)

    def test_undecodable_bytes_do_not_raise(self):
        out = readable.body_to_markdown(
            b"<article><p>\xff\xfe bad bytes here</p></article>",
            "text/html",
            "https://x.test/p",
        )
        self.assertIsInstance(out.markdown, str)


if __name__ == "__main__":
    unittest.main()


class WhenTheStripperEatsThePage(unittest.TestCase):
    """www.kernel.org came back refused."""

    FIXTURE = Path(__file__).resolve().parent / "fixtures" / "kernel.org.html"

    def setUp(self):
        self.body = self.FIXTURE.read_bytes()
        self.out = readable.body_to_markdown(
            self.body, "text/html; charset=utf-8", "https://www.kernel.org/"
        )

    def test_it_is_not_refused(self):
        self.assertFalse(self.out.refused, self.out.markdown[:200])

    def test_the_releases_table_survives(self):
        low = self.out.markdown.lower()
        self.assertIn("mainline", low)
        self.assertIn("longterm", low)

    def test_the_strip_still_drops_furniture_from_an_ordinary_page(self):
        # The guard is for a page the strip would gut, not a licence to
        # keep navigation everywhere: the article fixture loses its
        # menu.
        _t, md = readable.html_to_markdown(ARTICLE, "https://x.test/p")
        self.assertNotIn("Pricing", md)
        self.assertIn("cached prefix", md)

    def test_the_menu_is_not_printed_twice(self):
        low = self.out.markdown.lower()
        self.assertLessEqual(low.count("site news"), 1, self.out.markdown)
        self.assertLessEqual(low.count("(https://www.kernel.org/)"), 1)


class TheStripIsALadder(unittest.TestCase):
    """Three rungs, and the middle one is why the top can be a guess."""

    # Everything this page says is inside a <footer>, which the middle rung
    # drops as furniture.
    IN_THE_FOOTER = (
        "<html><head><title>Downloads</title></head><body>"
        "<nav><ul><li>Home</li><li>About</li></ul></nav>"
        "<footer><p>The 7.2.5 tarball is signed with the release key, "
        "and the signature is checked against the maintainer's own "
        "published fingerprint before anything is unpacked.</p>"
        "<p>Older releases stay available for as long as anyone is "
        "still building against them.</p></footer></body></html>"
    )

    def test_the_middle_rung_keeps_an_aside_and_drops_the_menu(self):
        page = (
            "<html><head><title>Releases</title></head><body>"
            "<nav><a href='/a'>Menu item one</a></nav>"
            "<aside><p>The mainline release is 7.2.5 and the longterm "
            "one is 6.12.44, both signed, both mirrored on the CDN "
            "that fronts every download here.</p></aside>"
            "</body></html>"
        )
        _t, md = readable.html_to_markdown(page, "https://x.test/")
        self.assertIn("mainline", md)
        self.assertNotIn("Menu item one", md)

    def test_the_light_rung_still_catches_what_the_middle_one_guts(self):
        _t, md = readable.html_to_markdown(
            self.IN_THE_FOOTER, "https://x.test/"
        )
        self.assertIn("signature is checked", md)


class AToastIsNotThePage(unittest.TestCase):
    """github.com's front page opened with three lines nobody can act on."""

    # The real markup, from the fetched page.
    PAGE = (
        "<html><body>"
        '<div class="js-flash-container">'
        '<span class="js-stale-session-flash-signed-in" hidden>You '
        "signed in with another tab or window. Reload to refresh your "
        "session.</span>"
        '<span class="js-stale-session-flash-signed-out" hidden>You '
        "signed out in another tab or window. Reload to refresh your "
        "session.</span></div>"
        "<article><h1>The future of building happens together</h1>"
        "<p>Tools and trends evolve, but collaboration endures. With "
        "this platform, developers, agents and code come together on "
        "one place, which is the sentence the extractor keeps.</p>"
        "</article></body></html>"
    )

    def setUp(self):
        _t, self.md = readable.html_to_markdown(self.PAGE, "https://x.test/")

    def test_the_toasts_are_gone(self):
        self.assertNotIn("another tab or window", self.md)

    def test_the_page_is_still_there(self):
        self.assertIn("collaboration endures", self.md)

    def test_a_word_that_merely_contains_one_is_not_furniture(self):
        # The control: the pattern is a word and not a substring, or
        # every flashcard deck and toaster review on the web loses its
        # body.
        page = (
            "<html><body><article class='flashcards-deck'>"
            "<h1>Flashcards</h1><p>A deck of flashcards is the oldest "
            "spaced-repetition tool there is, and this paragraph is "
            "long enough for the extractor to keep it.</p>"
            "</article></body></html>"
        )
        _t, md = readable.html_to_markdown(page, "https://x.test/")
        self.assertIn("spaced-repetition", md)


def _pdf_with_a_ligature() -> bytes:
    """A 644-byte PDF whose font remaps code 65 to the glyph named /fi."""
    content = b"BT /F1 24 Tf 72 700 Td (The Ale is here) Tj ET"
    objs = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
        b"/Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding "
        b"<< /Type /Encoding /Differences [65 /fi] >> >>",
        b"<< /Length %d >>\nstream\n" % len(content)
        + content
        + b"\nendstream",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offs = []
    for i, o in enumerate(objs, 1):
        offs.append(len(out))
        out += b"%d 0 obj\n" % i + o + b"\nendobj\n"
    start = len(out)
    out += b"xref\n0 %d\n" % (len(objs) + 1)
    out += b"0000000000 65535 f \n"
    for off in offs:
        out += b"%010d 00000 n \n" % off
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (
        len(objs) + 1,
        start,
    )
    return bytes(out)


class APdfLigatureIsNotAWord(unittest.TestCase):
    """Reproduced here from the mechanism rather than from that page, which no
    trace on this machine kept."""

    def setUp(self):
        self.out = readable.body_to_markdown(
            _pdf_with_a_ligature(), "application/pdf", "https://x.test/a.pdf"
        )

    def test_the_ligature_is_there_to_begin_with(self):
        # The control, and the reason the fix is not theoretical: pypdf
        # really does hand back one character here.
        from pypdf import PdfReader

        raw = PdfReader(io.BytesIO(_pdf_with_a_ligature()))
        self.assertIn("\ufb01", raw.pages[0].extract_text())

    def test_the_word_is_searchable(self):
        self.assertIn("file", self.out.markdown)
        self.assertNotIn("\ufb01", self.out.markdown)

    def test_the_rest_of_the_line_is_untouched(self):
        self.assertIn("The file is here", self.out.markdown)


class ResidueIsDropped(unittest.TestCase):
    """None of that is content, and each has a shape that cannot be prose."""

    PAGE = """<html><body><article>
    <h2></h2>
    <p>Advertisement</p>
    <a href="#after-ad">SKIP ADVERTISEMENT</a>
    <h2>The real heading</h2>
    <p>The real paragraph, long enough that the extractor keeps the
    article rather than throwing it away for being short.</p>
    <h3>   </h3>
    </article></body></html>"""

    def setUp(self):
        _t, self.md = readable.html_to_markdown(self.PAGE, "https://x.test/")

    def test_the_ad_lines_are_gone(self):
        self.assertNotIn("SKIP ADVERTISEMENT", self.md)
        self.assertNotRegex(self.md, r"(?m)^Advertisement$")

    def test_a_skip_to_content_link_is_gone_too(self):
        page = (
            "<html><body>"
            '<a href="#start">Skip to content</a>'
            "<article><h1>Real</h1><p>The real paragraph, long enough "
            "that the extractor keeps the article rather than throwing "
            "it away for being short.</p></article></body></html>"
        )
        _t, md = readable.html_to_markdown(page, "https://x.test/")
        self.assertNotIn("Skip to content", md)
        self.assertIn("real paragraph", md)

    def test_a_sentence_about_skipping_content_is_kept(self):
        # The control the whole residue rule is under: exact lines
        # only.
        page = (
            "<html><body><article><h1>Readers</h1><p>Some readers skip "
            "to content they care about and ignore the rest, which is "
            "a sentence and not a jump link, and it stays.</p>"
            "</article></body></html>"
        )
        _t, md = readable.html_to_markdown(page, "https://x.test/")
        self.assertIn("skip to content", md)

    def test_empty_headings_are_gone(self):
        self.assertNotRegex(self.md, r"(?m)^#+\s*$")

    def test_the_real_heading_and_paragraph_stay(self):
        self.assertIn("## The real heading", self.md)
        self.assertIn("real paragraph", self.md)


class ABarePageIsStillAPage(unittest.TestCase):
    """Nothing to strip, and the extractor has no article to prefer."""

    PAGE = (
        "<html><head><title>NeverSSL</title></head><body><h1>NeverSSL</h1>"
        "<p>This website is for when you try to open Facebook, Google, "
        "Amazon, etc on a wifi network, and nothing happens.</p>"
        "<p>Without the internet, you cannot get through. The captive "
        "portal never appears because every site is encrypted now.</p>"
        "<p>This site never uses SSL, so the portal can intercept it. "
        "Copyright 2026 and so on, no rights reserved.</p>"
        "</body></html>"
    )

    def test_it_comes_back_with_its_paragraphs(self):
        out = readable.body_to_markdown(
            self.PAGE.encode(), "text/html", "http://neverssl.com/"
        )
        self.assertFalse(out.refused, out.markdown[:100])
        self.assertIn("captive", out.markdown)


class ResidueLeavesCodeAlone(unittest.TestCase):
    """A lone `#` is a shell comment as often as an empty heading, and fetched
    documentation is full of fenced code."""

    PAGE = """<html><body><article>
    <p>Run the script, long enough a paragraph that the extractor keeps
    the article and its code block rather than deciding otherwise.</p>
    <pre><code>#
# a comment
echo hi
</code></pre>
    <h2></h2>
    </article></body></html>"""

    def test_a_lone_hash_inside_a_fence_survives(self):
        _t, md = readable.html_to_markdown(self.PAGE, "https://x.test/")
        fenced = md.split("```")[1]
        self.assertIn("\n#\n", "\n" + fenced.strip("\n") + "\n")
        self.assertIn("# a comment", fenced)

    def test_the_empty_heading_outside_it_still_goes(self):
        _t, md = readable.html_to_markdown(self.PAGE, "https://x.test/")
        prose = md.split("```")[0] + md.split("```")[-1]
        self.assertNotRegex(prose, r"(?m)^#+\s*$")
