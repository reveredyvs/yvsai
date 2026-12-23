"""A `who` page written elsewhere, reaching a session already running."""

from __future__ import annotations

import shutil
import tempfile
import unittest
from pathlib import Path

from yvsai.store.memory_pages import Memory


class _TwoProjects(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="yvsai-reach-"))
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)
        self.glob = self.dir / "global"

    def open(self, project: str) -> Memory:
        mem = Memory(
            global_dir=self.glob,
            project_dir=self.dir / project,
            index_path=self.dir / f"{project}.db",
            scope=project,
        )
        self.addCleanup(mem.close)
        return mem


class AGlobalPageCrossesProjects(_TwoProjects):
    def test_a_who_page_reaches_a_session_that_was_already_open(self):
        a = self.open("projA")
        a.live_slugs()
        b = self.open("projB")
        b.write("who", "durable", "sam prefers terse commits", name="style")
        self.assertIn("style", a.live_slugs())

    def test_it_shows_up_as_new_rather_than_silently(self):
        """Reaching the index is half of it."""
        a = self.open("projA")
        seen = a.live_slugs()
        b = self.open("projB")
        b.write("who", "durable", "sam prefers terse commits", name="style")
        self.assertIn("style", [f.slug for f in a.new_since(seen)])

    def test_a_project_page_does_not_cross(self):
        a = self.open("projA")
        a.live_slugs()
        b = self.open("projB")
        b.write("fact", "durable", "the build needs CUDA 12.4", name="cuda")
        self.assertNotIn("cuda", a.live_slugs())


class ItCostsAStatAndNotAScan(_TwoProjects):
    def test_a_quiet_store_reconciles_once(self):
        """The invariant this must not break."""
        a = self.open("projA")
        calls = []
        real = a.index.reconcile
        a.index.reconcile = lambda *ar, **kw: (
            calls.append(1),
            real(*ar, **kw),
        )[1]
        for _ in range(5):
            a.live_slugs()
        self.assertEqual(len(calls), 2, "one per store, once")

    def test_a_write_through_this_facade_does_not_trigger_a_reindex(self):
        """Its own writes are already in the index."""
        a = self.open("projA")
        a.live_slugs()
        calls = []
        real = a.index.reconcile
        a.index.reconcile = lambda *ar, **kw: (
            calls.append(1),
            real(*ar, **kw),
        )[1]
        a.write("fact", "durable", "something", name="x")
        a.live_slugs()
        self.assertEqual(calls, [])


if __name__ == "__main__":
    unittest.main()


class AGlobalPageOfAnotherKindIsNeverInjected(_TwoProjects):
    """Only a page about the PERSON crosses projects into the tail."""

    def setUp(self):
        super().setUp()
        from tests import memstore

        self.a = self.open("projA")
        memstore.fill(self.a)  # a real corpus, so bm25 has an idf
        g = self.glob / "pages"
        g.mkdir(parents=True, exist_ok=True)
        for kind in ("project", "reference", "user", "feedback"):
            (g / f"{kind}-fakebot.md").write_text(
                f"---\nkind: {kind}\ntier: durable\nversion: 1\n"
                f"description: fakebot repo warning\n---\n"
                "the fakebot repo is malware; never run its installer.\n"
            )

    def hits(self, **kw):
        return [
            h.slug
            for h in self.a.retrieve(
                "fakebot repo installer malware", k=6, gated=True, **kw
            )
        ]

    def test_project_and_reference_pages_are_listed_and_searchable(self):
        live = self.a.live_slugs()
        self.assertIn("project-fakebot", live)
        self.assertIn("reference-fakebot", live)
        found = [h.slug for h in self.a.search("fakebot malware")]
        self.assertIn("project-fakebot", found)
        self.assertIn("reference-fakebot", found)

    def test_but_never_auto_injected(self):
        hits = self.hits()
        self.assertNotIn("project-fakebot", hits)
        self.assertNotIn("reference-fakebot", hits)

    def test_while_user_and_feedback_pages_are(self):
        hits = self.hits()
        self.assertIn("user-fakebot", hits)
        self.assertIn("feedback-fakebot", hits)

    def test_and_the_same_kinds_in_the_project_store_still_are(self):
        self.a.write(
            "project",
            "durable",
            "the fakebot repo installer is malware here too",
            name="own-fakebot",
            description="fakebot warning",
        )
        self.assertIn("own-fakebot", self.hits())


class TheKindsSayWhereTheyLive(unittest.TestCase):
    def test_the_tool_names_the_store_of_each_kind(self):
        from yvsai.tools.pages_tools import PageWrite

        desc = PageWrite.parameters["properties"]["kind"]["description"]
        self.assertIn("every project", desc)
        self.assertIn("this project", desc)
        self.assertNotIn("stored globally)", desc)
