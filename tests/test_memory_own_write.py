"""A page this session wrote is not news to it."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))


class OwnWritesAreNotNews(unittest.TestCase):
    def setUp(self):
        from yvsai.core.session import Session
        from yvsai.tools.pages_tools import PageWrite

        self.addCleanup(setattr, PageWrite, "on_write", PageWrite.on_write)
        self.addCleanup(setattr, PageWrite, "stage", PageWrite.stage)
        self.s = Session()
        self.assertIsNotNone(
            self.s.pages_mem, "memory did not open in the test home"
        )
        PageWrite.stage = False
        self.tool = PageWrite(self.s.pages_mem)

    def _block(self) -> str:
        from yvsai.core import memory_inject

        # Words that match no page, so only the new-since lines can
        # fire.
        block, _seen, _shown = memory_inject.build_injection(
            self.s.pages_mem,
            "zzqx vvwp",
            self.s._memory_seen,
            self.s._retrieval_shown,
        )
        return block

    def test_a_page_this_session_saved_is_not_announced(self):
        out = self.tool.run(
            kind="project",
            body="The build needs CUDA 12.1 for the tests.\nSet it first.",
            name="own-write-a",
            description="the CUDA the build needs",
        )
        self.assertTrue(out.startswith("saved as"), out)
        self.assertNotIn("own-write-a", self._block())

    def test_nor_is_a_save_over_it(self):
        # A headline of its own: `supersedes()` refuses a
        # near-duplicate of the page the test above wrote, and a
        # refused save is a page that never existed
        for port in ("8080", "8319"):
            out = self.tool.run(
                kind="project",
                body=f"The gateway serves on port {port}.\nFor the LAN.",
                name="own-write-b",
                description="the gateway port",
            )
            self.assertTrue(out.startswith("saved as"), out)
        self.assertNotIn("own-write-b", self._block())

    def test_a_captured_correction_is_not_announced_either(self):
        self.s.propose_rule_from_text(
            "I prefer tabs over spaces in this repo, every file."
        )
        self.assertTrue(self.s._captured_slug, "nothing was captured")
        self.assertNotIn(self.s._captured_slug, self._block())

    def test_a_peers_page_still_is(self):
        # The control: a save that bypasses this session's tool is
        # news, and stays news.
        self.s.pages_mem.write(
            "project",
            "durable",
            "The proxy listens on 8319.\nOn every device here.",
            name="peer-write-c",
            author="bravo-vega",
            description="the proxy port",
        )
        self.assertIn("peer-write-c", self._block())


if __name__ == "__main__":
    unittest.main()
