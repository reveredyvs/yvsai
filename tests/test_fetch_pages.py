"""A long page is paged, not advertised as unreachable."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.core import readable  # noqa: E402

CAP = readable.MAX_CHARS


def para(n: int, sep: str = "\n\n") -> str:
    """`n` characters of text with paragraph breaks throughout."""
    out = []
    i = 0
    while sum(len(b) + len(sep) for b in out) < n:
        i += 1
        out.append(f"block {i:05d} " + ("word " * 18).strip())
    return sep.join(out)[:n]


class TheBackOffHasAFloor(unittest.TestCase):
    def test_a_page_with_no_late_break_still_fills_it(self):
        text = "intro\n\n" + ("x" * (CAP * 2))
        md, pages, cut = readable.bound(text)
        self.assertTrue(cut)
        self.assertGreater(
            len(md),
            CAP * 0.8,
            "the back-off ate the page to reach a paragraph break",
        )

    def test_a_clean_break_is_still_preferred(self):
        text = para(CAP * 2)
        md, pages, cut = readable.bound(text)
        self.assertTrue(cut)
        body = md.split("\n\n…")[0]
        self.assertFalse(body.rstrip().endswith("wor"), body[-40:])

    def test_a_short_page_is_untouched(self):
        md, pages, cut = readable.bound("just a line")
        self.assertEqual(md, "just a line")
        self.assertEqual(pages, 1)
        self.assertFalse(cut)


class ItCountsPages(unittest.TestCase):
    def test_a_short_page_is_one(self):
        self.assertEqual(readable.bound("short")[1], 1)

    def test_a_long_page_is_several(self):
        text = para(CAP * 3)
        self.assertGreaterEqual(readable.bound(text)[1], 3)

    def test_the_count_does_not_depend_on_the_page_asked_for(self):
        # Otherwise "page 2 of 4" becomes "page 2 of 3" further in, and
        # the model cannot tell whether it has reached the end.
        text = para(CAP * 3)
        counts = {readable.bound(text, page=p)[1] for p in (1, 2, 3)}
        self.assertEqual(len(counts), 1, counts)


class EachPageIsDifferentAndNothingIsLost(unittest.TestCase):
    def setUp(self):
        self.text = para(CAP * 3)
        self.n = readable.bound(self.text)[1]

    def body(self, page: int) -> str:
        md, _n, _cut = readable.bound(self.text, page=page)
        return md.split("\n\n… page")[0]

    def test_the_pages_differ(self):
        seen = [self.body(p) for p in range(1, self.n + 1)]
        self.assertEqual(len(seen), len(set(seen)), "a page repeated")

    def test_together_they_are_the_whole_page(self):
        # The claim the whole feature rests on. Joined back up, every
        # word of the extracted text is there and in order.
        joined = " ".join(self.body(p) for p in range(1, self.n + 1))
        self.assertEqual(joined.split(), self.text.split())

    def test_the_last_page_says_so(self):
        md, n, cut = readable.bound(self.text, page=self.n)
        self.assertFalse(cut, "the last page still claims there is more")

    def test_a_page_past_the_end_says_where_the_end_is(self):
        md, n, _cut = readable.bound(self.text, page=99)
        self.assertIn(str(n), md)
        self.assertIn("99", md)

    def test_page_zero_and_below_are_the_first_page(self):
        first = self.body(1)
        for p in (0, -3):
            with self.subTest(page=p):
                self.assertEqual(self.body(p), first)


class TheFooterSaysHowToGoOn(unittest.TestCase):
    def test_it_names_the_page_and_the_total(self):
        md, n, _ = readable.bound(para(CAP * 3), page=1)
        self.assertIn("1", md)
        self.assertIn(str(n), md)

    def test_it_names_the_parameter_rather_than_a_different_url(self):
        md, _n, _ = readable.bound(para(CAP * 3), page=1)
        self.assertIn("page=2", md)
        self.assertNotIn("more specific URL", md)

    def test_and_a_middle_page_points_further_on(self):
        md, _n, _ = readable.bound(para(CAP * 4), page=2)
        self.assertIn("page=3", md)


class TheWholePipelineKeepsIt(unittest.TestCase):
    """`body_to_markdown` is what the tool calls, so it has to carry it."""

    def html(self, n: int) -> bytes:
        body = "".join(f"<p>{'word ' * 30}</p>" for _ in range(n))
        return f"<html><body><article>{body}</article></body></html>".encode()

    def test_a_long_body_reports_its_pages(self):
        r = readable.body_to_markdown(self.html(900), "text/html", "u")
        self.assertGreater(r.pages, 1, f"{len(r.markdown)} chars")
        self.assertTrue(r.truncated)

    def test_and_page_two_is_reachable(self):
        one = readable.body_to_markdown(self.html(900), "text/html", "u")
        two = readable.body_to_markdown(
            self.html(900), "text/html", "u", page=2
        )
        self.assertNotEqual(one.markdown, two.markdown)

    def test_a_short_body_is_one_page_and_says_nothing(self):
        # The control: nothing that fits gains a footer about paging.
        r = readable.body_to_markdown(self.html(2), "text/html", "u")
        self.assertEqual(r.pages, 1)
        self.assertNotIn("page=", r.markdown)


if __name__ == "__main__":
    unittest.main()
