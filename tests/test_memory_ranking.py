"""What comes back first, and why."""

from __future__ import annotations

import shutil
import tempfile
import time
import unittest
from pathlib import Path

from yvsai.store.memory_pages import Memory


class _Store(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="yvsai-rank-"))
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)
        self.mem = Memory(
            global_dir=self.dir / "g",
            project_dir=self.dir / "p",
            index_path=self.dir / "index.db",
            scope="proj",
        )
        self.addCleanup(self.mem.close)

    def first(self, query):
        hits = self.mem.search(query, limit=5)
        return hits[0].slug if hits else ""

    def _age(self, slug, days):
        """Backdate a page, simulating time."""
        from datetime import datetime, timezone

        store, _ = self.mem._store_and_page(slug)
        when = datetime.fromtimestamp(time.time() - days * 86400, timezone.utc)
        store.amend(slug, created=when.replace(microsecond=0).isoformat())


class BM25AlreadyGetsTheSubjectRight(_Store):
    """Kept as controls: they are what goes red if the ranking is ever changed
    past the behaviour it already had."""

    def test_the_page_named_for_the_subject_wins(self):
        """One page IS the answer; the other merely says the word a lot."""
        self.mem.write(
            "howto",
            "durable",
            "deploy the proxy\n\nRun make deploy.",
            name="deploy-the-proxy",
        )
        self.mem.write(
            "fact",
            "durable",
            "notes on the estate\n\n"
            + "the proxy is old. the proxy was moved. the proxy has a "
            "certificate. the proxy logs to journald. the proxy is not "
            "the gateway. the proxy needs a restart weekly.",
            name="estate-notes",
        )
        self.assertEqual(self.first("deploy the proxy"), "deploy-the-proxy")

    def test_a_name_that_shares_a_word_does_not_win(self):
        """The other direction: a page whose body answers the question must not
        lose to one whose NAME happens to share a word."""
        self.mem.write(
            "fact", "durable", "proxy timeouts\n\nunrelated.", name="proxy-x"
        )
        self.mem.write(
            "howto",
            "durable",
            "restarting the gateway\n\nsystemctl restart gateway, then "
            "check the gateway health endpoint, then tail the gateway log.",
            name="gateway-restart",
        )
        self.assertEqual(self.first("restart the gateway"), "gateway-restart")


class RecencyOnlyBreaksTies(_Store):
    def test_the_newer_of_two_equal_pages_comes_first(self):
        """The names are adversarial and they have to be."""
        self.mem.write(
            "fact", "durable", "cuda version is pinned", name="aa-stale"
        )
        self._age("aa-stale", 400)
        self.mem.write(
            "fact", "durable", "cuda version is pinned", name="zz-fresh"
        )
        self.assertEqual(self.first("cuda version pinned"), "zz-fresh")

    def test_it_does_not_outrank_relevance(self):
        """A note written this morning about something else must not displace
        the one that answers the question."""
        self.mem.write(
            "howto",
            "durable",
            "resetting the database\n\ndrop it and run the migrations.",
            name="db-reset",
        )
        self._age("db-reset", 300)
        self.mem.write("fact", "durable", "lunch is at one", name="lunch")
        self.assertEqual(self.first("reset the database"), "db-reset")


class TheOldPropertiesSurvive(_Store):
    def test_a_pinned_page_still_outranks_an_equal_one(self):
        self.mem.write("fact", "durable", "the port is 8080", name="a")
        self.mem.write(
            "fact", "durable", "the port is 8080", name="b", pinned=True
        )
        self.assertEqual(self.first("the port"), "b")

    def test_nothing_matching_is_still_quiet(self):
        self.mem.write("fact", "durable", "the port is 8080", name="a")
        self.assertEqual(self.mem.search("kangaroo"), [])

    def test_a_tombstoned_page_is_still_gone(self):
        self.mem.write("fact", "durable", "the port is 8080", name="a")
        self.mem.forget("a")
        self.assertEqual(self.mem.search("the port"), [])

    def test_the_ranking_is_reproducible(self):
        for i in range(5):
            self.mem.write("fact", "durable", f"the port is {i}", name=f"p{i}")
        a = [h.slug for h in self.mem.search("the port", limit=5)]
        b = [h.slug for h in self.mem.search("the port", limit=5)]
        self.assertEqual(a, b)


if __name__ == "__main__":
    unittest.main()


class RelevanceFirstAuthorityBreaksTies(_Store):
    """Relevance is the order now; kind, tier and pin decide only between pages
    whose relevance is close."""

    def test_a_weak_match_on_a_pinned_page_loses_to_a_strong_one(self):
        for i, topic in enumerate(("lunch", "backups", "the garden", "dns")):
            self.mem.write(
                "fact", "durable", f"{topic} notes {i}", name=f"filler-{i}"
            )
        self.mem.write(
            "who",
            "durable",
            "about the person\n\nlikes the port wine, works at the desk, "
            "has a host of hobbies and other things besides.",
            name="profile",
            pinned=True,
        )
        self.mem.write(
            "fact",
            "durable",
            "the port is 8080 and the host is localhost",
            name="service-port",
        )
        self.assertEqual(
            self.first("port 8080 host localhost"), "service-port"
        )

    def test_stop_words_are_not_matched(self):
        """`memory_search` OR-ed every token, so "how do I run the tests"
        matched every page containing "the" or "I"."""
        self.mem.write(
            "fact", "durable", "the port is 8080", name="service-port"
        )
        self.assertEqual(self.mem.search("the is a"), [])

    def test_equal_relevance_is_still_decided_by_pin_then_kind(self):
        # Two paragraphs each: a page that is only its headline carries
        # no kind weight, so one-line bodies here would tie on kind and
        # fall to the slug.
        why = "\n\nbecause the proxy listens there"
        self.mem.write(
            "project", "durable", "the port is 8080" + why, name="a"
        )
        self.mem.write(
            "feedback", "durable", "the port is 8080" + why, name="b"
        )
        self.mem.write(
            "fact", "durable", "the port is 8080", name="c", pinned=True
        )
        self.assertEqual(
            [h.slug for h in self.mem.search("port 8080")], ["c", "b", "a"]
        )

    def test_a_bare_page_ties_on_kind_and_a_pin_still_counts(self):
        self.mem.write("project", "durable", "the port is 8080", name="a")
        self.mem.write("feedback", "durable", "the port is 8080", name="b")
        self.mem.write(
            "fact", "durable", "the port is 8080", name="c", pinned=True
        )
        self.assertEqual(
            [h.slug for h in self.mem.search("port 8080")], ["c", "a", "b"]
        )


class AgainstARealShapedStore(_Store):
    """Eighty pages from a real project, names and headlines only, plus a long
    pinned profile."""

    def setUp(self):
        super().setUp()
        from tests import memstore

        memstore.fill(self.mem)

    def test_a_vague_query_does_not_return_the_profile_first(self):
        for q in (
            "how do I run the tests",
            "what is the deploy port",
            "which timezone is the user in",
        ):
            self.assertNotEqual(self.first(q), "user-profile", q)

    def test_a_specific_query_finds_its_page(self):
        self.assertIn("pydantic", self.first("pydantic alias"))
        self.assertEqual(self.first("deploy facts"), "ordersmcp-deploy-facts")
