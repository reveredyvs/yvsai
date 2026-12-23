"""The model-facing memory tools over the pages store."""

from __future__ import annotations

import shutil
import tempfile
import unittest
from pathlib import Path

from yvsai.store.memory_pages import Memory
from yvsai.tools.pages_tools import PageRead, PageSearch, PageWrite


class _Base(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="yvsai-tools-"))
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)
        self.mem = Memory(
            global_dir=self.dir / "global",
            project_dir=self.dir / "proj",
            index_path=self.dir / "index.db",
            scope="myproj",
        )
        self.addCleanup(self.mem.close)
        self.write = PageWrite(self.mem)
        self.search = PageSearch(self.mem)
        self.read = PageRead(self.mem)


class WriteTool(_Base):
    def test_write_returns_the_slug(self):
        out = self.write.run(
            description="what this page is about",
            kind="fact",
            tier="durable",
            body="the base_url is the root",
            name="base-url",
        )
        self.assertIn("base-url", out)

    def test_an_unnamed_write_is_refused(self):
        """`name` is required now."""
        out = self.write.run(
            description="what this page is about",
            kind="fact",
            tier="durable",
            body="the base_url is the root",
        )
        self.assertTrue(out.startswith("error"))
        self.assertIn("name", out)

    def test_write_reports_coercion(self):
        out = self.write.run(
            description="what this page is about",
            kind="bogus",
            tier="forever",
            body="something worth keeping",
            name="worth-keeping",
        )
        self.assertIn("coerc", out.lower())

    def test_empty_body_is_an_error(self):
        out = self.write.run(
            kind="fact", tier="durable", body="  ", description="d"
        )
        self.assertTrue(out.startswith("error"))


class SearchTool(_Base):
    def test_search_lists_a_hit(self):
        self.mem.write("fact", "durable", "the base_url is the root")
        self.assertIn("base-url", self.search.run(query="base_url"))

    def test_search_with_no_hits_says_so(self):
        self.assertIn("no", self.search.run(query="zxcvbnm").lower())


class ReadTool(_Base):
    def test_read_returns_the_body(self):
        self.mem.write("fact", "durable", "the base_url is the root")
        out = self.read.run(name="the-base-url-is-the-root")
        self.assertIn("base_url", out)

    def test_read_missing_is_an_error(self):
        self.assertTrue(self.read.run(name="nope").startswith("error"))


if __name__ == "__main__":
    unittest.main()


class PinForgetFeedbackTools(_Base):
    def _tools(self):
        from yvsai.tools.pages_tools import PageFeedback, PageForget, PagePin

        return PagePin(self.mem), PageForget(self.mem), PageFeedback(self.mem)

    def test_pin_sets_pinned(self):
        self.mem.write("fact", "durable", "alpha body", name="a")
        pin, _, _ = self._tools()
        out = pin.run(name="a", on=True)
        self.assertIn("pin", out.lower())
        self.assertTrue(self.mem.index.get("a").pinned)

    def test_pin_missing_is_error(self):
        pin, _, _ = self._tools()
        self.assertTrue(pin.run(name="nope").startswith("error"))

    def test_forget_hides_from_search(self):
        self.mem.write("fact", "durable", "findable body", name="a")
        _, forget, _ = self._tools()
        forget.run(name="a")
        self.assertEqual(self.mem.search("findable"), [])

    def test_feedback_wrong_tombstones(self):
        self.mem.write("fact", "durable", "stuff here", name="a")
        _, _, fb = self._tools()
        fb.run(name="a", verdict="wrong")
        self.assertEqual(self.mem.search("stuff"), [])

    def test_feedback_bad_verdict_is_error(self):
        self.mem.write("fact", "durable", "stuff here", name="a")
        _, _, fb = self._tools()
        self.assertTrue(fb.run(name="a", verdict="meh").startswith("error"))


class WriteAnnounceAndStage(_Base):
    def test_write_announces_via_on_write(self):
        from yvsai.tools.pages_tools import PageWrite

        seen = []
        PageWrite.on_write = staticmethod(
            lambda summary, staged, slug="": seen.append(staged)
        )
        try:
            self.write.run(
                description="what this page is about",
                kind="fact",
                tier="durable",
                body="announced body",
                name="announced",
            )
            self.assertEqual(seen, [False])
        finally:
            PageWrite.on_write = None

    def test_stage_holds_the_write_unwritten(self):
        from yvsai.tools.pages_tools import PageWrite

        PageWrite.stage = True
        PageWrite.pending = []
        try:
            out = self.write.run(
                description="what this page is about",
                kind="fact",
                tier="durable",
                body="held body text",
                name="held-body",
            )
            self.assertIn("approve", out.lower())
            self.assertEqual(self.mem.search("held"), [])  # not written
            self.assertEqual(len(PageWrite.pending), 1)
        finally:
            PageWrite.stage = False
            PageWrite.pending = []


class TheProposeSeam(_Base):
    def test_propose_appends_a_validated_pending_entry(self):
        from yvsai.tools.pages_tools import PageWrite

        PageWrite.pending = []
        try:
            PageWrite.propose("rule", "durable", "always X", source="you")
            self.assertEqual(len(PageWrite.pending), 1)
            e = PageWrite.pending[0]
            self.assertEqual(e["kind"], "feedback")  # rule maps to feedback
            # `source` is the pronoun the user reads; `author` is a
            # name.
            self.assertEqual(e["source"], "you")
            self.assertNotEqual(e["author"], "you")
        finally:
            PageWrite.pending = []

    def test_propose_announces_and_traces(self):
        from yvsai.tools.pages_tools import PageWrite

        seen = []
        PageWrite.pending = []
        PageWrite.on_write = staticmethod(
            lambda s, staged, slug="": seen.append(staged)
        )
        try:
            PageWrite.propose(
                "fact", "durable", "a thing", source="sub-agent r1"
            )
            self.assertEqual(seen, [True])  # announced as staged
        finally:
            PageWrite.on_write = None
            PageWrite.pending = []

    def test_propose_coerces_a_bad_kind(self):
        from yvsai.tools.pages_tools import PageWrite

        PageWrite.pending = []
        try:
            PageWrite.propose("bogus", "forever", "body", source="you")
            self.assertEqual(PageWrite.pending[0]["kind"], "project")
            self.assertEqual(PageWrite.pending[0]["tier"], "durable")
        finally:
            PageWrite.pending = []


class AWriteSaysWhoWroteIt(_Base):
    def test_a_page_records_this_process(self):
        from yvsai.core import identity

        PageWrite(self.mem).run(
            description="what this page is about",
            kind="fact",
            tier="durable",
            body="the build needs CUDA",
            name="a",
        )
        page = self.mem.read("a")
        self.assertEqual(page.meta.get("author"), identity.whoami())

    def test_it_never_says_you(self):
        PageWrite(self.mem).run(
            description="what this page is about",
            kind="fact",
            tier="durable",
            body="x",
            name="b",
        )
        self.assertNotEqual(self.mem.read("b").meta.get("author"), "you")


class AProposalsSourceIsNotItsAuthor(_Base):
    """Two different questions that shared one field and one word."""

    def test_a_proposal_records_both(self):
        from yvsai.core import identity

        try:
            PageWrite.propose("fact", "durable", "body", source="you")
            row = PageWrite.pending[0]
            self.assertEqual(row["source"], "you")
            self.assertEqual(row["author"], identity.whoami())
        finally:
            PageWrite.pending = []

    def test_no_proposal_is_authored_by_a_pronoun(self):
        try:
            for src in ("you", "the model", "consolidation"):
                PageWrite.propose("fact", "durable", "b", source=src)
            authors = [r["author"] for r in PageWrite.pending]
            self.assertNotIn("you", authors)
        finally:
            PageWrite.pending = []


if __name__ == "__main__":
    unittest.main()


class TheTierVocabularyIsTwoWords(unittest.TestCase):
    """The schema teaches the model the tiers, so it has to teach the two that
    exist and say what each means."""

    def test_the_enum_and_its_description(self):
        from yvsai.tools.pages_tools import PageWrite

        tier = PageWrite.parameters["properties"]["tier"]
        self.assertEqual(tier["enum"], ["durable", "session"])
        self.assertNotIn("episodic", tier["description"])
        self.assertIn("unread", tier["description"])
