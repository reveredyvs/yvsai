"""URLs that are better fetched somewhere else."""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
os.environ.setdefault("YVSAI_HOME", tempfile.mkdtemp())

from yvsai.core import fetching  # noqa: E402


class GitHubBlobBecomesRaw(unittest.TestCase):
    def test_a_blob_url_is_rewritten(self):
        self.assertEqual(
            fetching.rewrite("https://github.com/o/r/blob/main/a/b.py"),
            "https://raw.githubusercontent.com/o/r/main/a/b.py",
        )

    def test_a_ref_with_a_slash_survives(self):
        # A branch called feature/x: raw takes the same segments in the
        # same order, so nothing has to be guessed about where the ref
        # ends.
        self.assertEqual(
            fetching.rewrite("https://github.com/o/r/blob/feature/x/f.md"),
            "https://raw.githubusercontent.com/o/r/feature/x/f.md",
        )

    def test_anything_else_is_left_alone(self):
        for url in (
            "https://github.com/o/r",
            "https://github.com/o/r/tree/main/dir",
            "https://github.com/o/r/pull/1",
            "https://example.com/blob/main/x",
            "https://raw.githubusercontent.com/o/r/main/x",
        ):
            with self.subTest(url=url):
                self.assertEqual(fetching.rewrite(url), url)


class TheToolFetchesTheRewrittenAddress(unittest.TestCase):
    def test_the_raw_file_is_what_leaves_the_machine(self):
        from yvsai.tools.fetch import Fetch

        seen = []

        def fake(url, on_hop=None, **kw):
            seen.append(url)
            return b"the file itself", "text/plain", url, 200

        real = fetching.fetch
        fetching.fetch = fake
        self.addCleanup(setattr, fetching, "fetch", real)
        tool = Fetch()
        tool.approval_hook = lambda target, desc: "once"
        out = tool.run(url="https://github.com/o/r/blob/main/x.md")
        self.assertEqual(
            seen, ["https://raw.githubusercontent.com/o/r/main/x.md"]
        )
        self.assertIn("the file itself", out)
        self.assertIn("raw.githubusercontent.com", out)


if __name__ == "__main__":
    unittest.main()
