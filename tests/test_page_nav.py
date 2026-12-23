"""A paged fetch says which OTHER pages carry something relevant."""

from __future__ import annotations

import os
import tempfile
import types
import unittest

os.environ.setdefault("YVSAI_HOME", tempfile.mkdtemp())

from tests.test_fetch_pages import CAP, para  # noqa: E402
from yvsai.core import fetching, readable  # noqa: E402
from yvsai.tools import fetch as F  # noqa: E402
from yvsai.tools import permissions  # noqa: E402


class Heads(unittest.TestCase):
    def test_a_long_text_has_one_head_per_page(self):
        text = para(CAP * 5)
        n = readable.bound(text)[1]
        heads = readable.page_heads(text)
        self.assertEqual(len(heads), n)
        self.assertTrue(all(len(h) <= readable.HEAD_CHARS for h in heads))
        self.assertTrue(heads[0].startswith("block 00001"))

    def test_a_short_text_has_no_heads(self):
        self.assertEqual(readable.page_heads("short"), [])

    def test_body_to_markdown_carries_them_past_three_pages(self):
        r = readable.body_to_markdown(
            para(CAP * 5).encode(), "text/plain", "u"
        )
        self.assertGreater(r.pages, 3)
        self.assertEqual(len(r.heads), r.pages)
        two = readable.body_to_markdown(
            para(CAP * 2).encode(), "text/plain", "u"
        )
        self.assertLessEqual(two.pages, 3)
        self.assertEqual(two.heads, [])


class TheLine(unittest.TestCase):
    def setUp(self):
        self.text = para(CAP * 5)
        real_fetch, real_check = fetching.fetch, fetching.check_url
        fetching.fetch = lambda url, on_hop=None: (
            self.text.encode(),
            "text/plain",
            url,
            200,
        )
        fetching.check_url = lambda hop: types.SimpleNamespace(
            verdict="allow", reason=""
        )
        self.addCleanup(setattr, fetching, "fetch", real_fetch)
        self.addCleanup(setattr, fetching, "check_url", real_check)
        was = permissions.approvals.session_yolo
        permissions.approvals.session_yolo = True
        self.addCleanup(setattr, permissions.approvals, "session_yolo", was)
        self.addCleanup(setattr, F.Fetch, "rank_heads", None)

    def test_without_the_hook_the_footer_stands_alone(self):
        out = F.Fetch().run(url="https://x/long")
        self.assertIn("page 1 of", out)
        self.assertNotIn("also matches", out)

    def test_with_the_hook_two_other_pages_are_named(self):
        F.Fetch.rank_heads = staticmethod(
            lambda heads: [(0, 0.9), (3, 0.6), (5, 0.5), (2, 0.1)]
        )
        out = F.Fetch().run(url="https://x/long")
        self.assertIn("page 1 of 6", out)
        self.assertTrue(
            out.rstrip().endswith("(the question also matches pages 4 and 6)"),
            out[-200:],
        )

    def test_the_current_page_is_never_named(self):
        F.Fetch.rank_heads = staticmethod(lambda heads: [(1, 0.9), (0, 0.8)])
        out = F.Fetch().run(url="https://x/long", page=2)
        self.assertIn("also matches page 1)", out)
        self.assertNotIn("pages 2", out)

    def test_below_the_floor_no_line(self):
        F.Fetch.rank_heads = staticmethod(lambda heads: [(3, 0.1)])
        out = F.Fetch().run(url="https://x/long")
        self.assertNotIn("also matches", out)

    def test_a_hook_that_raises_costs_nothing(self):
        def boom(heads):
            raise RuntimeError("gone")

        F.Fetch.rank_heads = staticmethod(boom)
        out = F.Fetch().run(url="https://x/long")
        self.assertIn("page 1 of", out)


if __name__ == "__main__":
    unittest.main()
