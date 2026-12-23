"""The derived SQLite/FTS5 index over the pages store."""

from __future__ import annotations

import shutil
import sqlite3
import tempfile
import unittest
from pathlib import Path

from yvsai.store.memory_index import MemoryIndex, assert_fts5
from yvsai.store.pages import Page, PageStore


class Fts5BootCheck(unittest.TestCase):
    def test_real_build_has_fts5(self):
        assert_fts5(sqlite3.connect(":memory:"))  # must not raise here

    def test_missing_fts5_raises_a_clear_error(self):
        class NoFts5:
            def execute(self, *a):
                raise sqlite3.OperationalError("no such module: fts5")

        with self.assertRaises(RuntimeError) as cm:
            assert_fts5(NoFts5())
        self.assertIn("FTS5", str(cm.exception))


class IndexingAndSearch(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="yvsai-idx-"))
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)
        self.idx = MemoryIndex(self.dir / "index.db")
        self.addCleanup(self.idx.close)

    def test_indexed_page_is_found_by_keyword(self):
        self.idx.index(
            "base-url", "fact", "durable", "the base_url is the root"
        )
        self.assertEqual(
            [h.slug for h in self.idx.search("base_url")], ["base-url"]
        )

    def test_search_miss_returns_empty(self):
        self.idx.index("x", "fact", "durable", "apples and oranges")
        self.assertEqual(self.idx.search("bananas"), [])

    def test_all_returns_every_indexed_page(self):
        self.idx.index("a", "fact", "durable", "body a")
        self.idx.index("b", "rule", "durable", "body b", pinned=True)
        rows = self.idx.all()
        self.assertEqual({r.slug for r in rows}, {"a", "b"})
        self.assertTrue(next(r for r in rows if r.slug == "b").pinned)

    def test_pinned_rule_outranks_a_plain_fact_on_equal_match(self):
        self.idx.index(
            "a", "rule", "durable", "deploy the widget", pinned=True
        )
        self.idx.index("b", "fact", "durable", "deploy the widget")
        self.assertEqual(self.idx.search("deploy widget")[0].slug, "a")


class ABarePageCarriesNoKindWeight(unittest.TestCase):
    """A correction is saved the moment it is typed, one line in the user's
    words, and `feedback` carries the top kind weight."""

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="yvsai-bare-"))
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)
        self.idx = MemoryIndex(self.dir / "index.db")
        self.addCleanup(self.idx.close)
        for i in range(30):
            self.idx.index(
                f"other-{i}", "project", "durable", f"unrelated {i}"
            )

    def test_a_full_user_page_outranks_a_bare_feedback_line(self):
        # Same words, so bm25 cannot tell them apart; only the shape
        # does.
        self.idx.index(
            "bare", "feedback", "durable", "deploy the widget because it ships"
        )
        self.idx.index(
            "full",
            "user",
            "durable",
            "deploy the widget\n\nbecause it ships",
        )
        self.assertEqual(
            [h.slug for h in self.idx.search("deploy widget")],
            ["full", "bare"],
        )

    def test_a_full_feedback_page_keeps_its_weight(self):
        self.idx.index(
            "fb",
            "feedback",
            "durable",
            "deploy the widget\n\nbecause it ships",
        )
        self.idx.index(
            "us", "user", "durable", "deploy the widget\n\nbecause it ships"
        )
        self.assertEqual(
            [h.slug for h in self.idx.search("deploy widget")], ["fb", "us"]
        )


class Reconcile(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="yvsai-recon-"))
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)
        self.store = PageStore(self.dir / "mem")
        self.idx = MemoryIndex(self.dir / "index.db")
        self.addCleanup(self.idx.close)

    def test_reconcile_indexes_all_store_pages_with_scope(self):
        self.store.write(Page(kind="fact", tier="durable", body="alpha beta"))
        self.store.write(Page(kind="rule", tier="durable", body="gamma delta"))
        self.idx.reconcile(self.store, scope="proj")
        self.assertEqual(
            {h.slug for h in self.idx.search("alpha")}, {"alpha-beta"}
        )
        self.assertEqual(self.idx.search("gamma")[0].scope, "proj")

    def test_reconcile_reads_pinned_from_frontmatter(self):
        self.store.write(
            Page(
                kind="rule",
                tier="durable",
                body="pin me",
                meta={"pinned": "true"},
            )
        )
        self.idx.reconcile(self.store)
        row = self.idx.get("pin-me")
        self.assertTrue(row.pinned)


class WikilinkGraph(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="yvsai-graph-"))
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)
        self.idx = MemoryIndex(self.dir / "index.db")
        self.addCleanup(self.idx.close)

    def test_links_are_parsed_from_the_body(self):
        self.idx.index("a", "fact", "durable", "see [[b]] and [[c]] for more")
        self.assertEqual(set(self.idx.links_from("a")), {"b", "c"})

    def test_backlinks_find_who_points_here(self):
        self.idx.index("a", "fact", "durable", "see [[target]]")
        self.idx.index("b", "fact", "durable", "also [[target]]")
        self.idx.index("target", "fact", "durable", "the thing")
        self.assertEqual(set(self.idx.backlinks("target")), {"a", "b"})

    def test_reindexing_refreshes_links(self):
        self.idx.index("a", "fact", "durable", "see [[b]]")
        self.idx.index("a", "fact", "durable", "now see [[c]] instead")
        self.assertEqual(set(self.idx.links_from("a")), {"c"})

    def test_neighbors_are_both_directions(self):
        self.idx.index("a", "fact", "durable", "points to [[b]]")
        self.idx.index("b", "fact", "durable", "plain")
        self.idx.index("c", "fact", "durable", "points to [[a]]")
        self.assertEqual(set(self.idx.neighbors("a")), {"b", "c"})


if __name__ == "__main__":
    unittest.main()


class CrossThread(unittest.TestCase):
    """The index is created at boot (UI thread) but used from the turn's worker
    thread and at /compact."""

    def test_index_and_search_from_another_thread(self):
        import threading as _th

        d = Path(tempfile.mkdtemp(prefix="yvsai-xthread-"))
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        idx = MemoryIndex(d / "index.db")  # created on THIS thread
        self.addCleanup(idx.close)
        err = []
        hits = []

        def worker():
            try:
                idx.index("a", "fact", "durable", "deploy the widget")
                hits.extend(idx.search("widget"))
                idx.sweep()
            except Exception as e:  # noqa: BLE001
                err.append(e)

        t = _th.Thread(target=worker)
        t.start()
        t.join()
        self.assertEqual(err, [], f"cross-thread use raised: {err}")
        self.assertEqual([h.slug for h in hits], ["a"])


class CreatedAtComesFromThePage(unittest.TestCase):
    """The index's `created_at` is read off the page's frontmatter, not off the
    clock at the moment a project's index first saw it."""

    def setUp(self):
        import shutil
        import tempfile
        from pathlib import Path

        from yvsai.store.pages import Page, PageStore

        self.dir = Path(tempfile.mkdtemp(prefix="yvsai-created-"))
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)
        self.store = PageStore(self.dir / "store")
        self.store.write(
            Page("fact", "durable", "old note", {"created": "2026-01-01"}),
            name="old",
        )
        self.idx = MemoryIndex(self.dir / "index.db")
        self.addCleanup(self.idx.close)

    def test_reconcile_uses_the_frontmatter_date(self):
        import time

        self.idx.reconcile(self.store, scope="p")
        stamped = self.idx.dynamics("old").created_at
        self.assertLess(stamped, time.time() - 30 * 86400)

    def test_and_corrects_a_row_that_was_stamped_by_the_clock(self):
        import time

        self.idx.index("old", "fact", "durable", "old note", "p")
        self.assertGreater(
            self.idx.dynamics("old").created_at, time.time() - 60
        )
        self.idx.reconcile(self.store, scope="p")
        self.assertLess(
            self.idx.dynamics("old").created_at, time.time() - 30 * 86400
        )

    def test_a_page_with_no_date_keeps_the_insert_stamp(self):
        self.store.write(Page("fact", "durable", "undated"), name="undated")
        before = self.idx.dynamics("undated")
        self.assertIsNone(before)
        self.idx.reconcile(self.store, scope="p")
        first = self.idx.dynamics("undated").created_at
        self.idx.reconcile(self.store, scope="p")
        self.assertEqual(self.idx.dynamics("undated").created_at, first)


class TheDescriptionIsSearchable(unittest.TestCase):
    """`description` was required at write and read by nothing: not indexed,
    not shown, not compared."""

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="yvsai-desc-"))
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)
        self.idx = MemoryIndex(self.dir / "index.db")
        self.addCleanup(self.idx.close)

    def test_a_word_only_in_the_description_finds_the_page(self):
        self.idx.index(
            "x",
            "project",
            "durable",
            "the base url is the root",
            description="where the proxy listens",
        )
        self.assertEqual([h.slug for h in self.idx.search("proxy")], ["x"])

    def test_a_word_only_in_the_slug_finds_the_page(self):
        self.idx.index("typer-command-flattening", "project", "durable", "x")
        self.assertEqual(
            [h.slug for h in self.idx.search("flattening")],
            ["typer-command-flattening"],
        )

    def test_a_description_match_outranks_a_body_mention(self):
        # A corpus of two is not a corpus: bm25's idf is the log of how
        # rare a term is
        for i in range(30):
            self.idx.index(
                f"other-{i}", "project", "durable", f"unrelated {i}"
            )
        filler = " ".join(f"word{i}" for i in range(60))
        self.idx.index(
            "about-it",
            "project",
            "durable",
            filler,
            description="the playwright suite is serial",
        )
        self.idx.index(
            "mentions-it",
            "project",
            "durable",
            "playwright " + filler,
        )
        self.assertEqual(
            [h.slug for h in self.idx.search("playwright")][0], "about-it"
        )


class WordsAreStemmed(unittest.TestCase):
    """Keyword retrieval's ceiling is the words themselves; the cheap step
    inside FTS5 is the porter stemmer, so "tests" finds "testing"."""

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="yvsai-stem-"))
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)
        self.idx = MemoryIndex(self.dir / "index.db")
        self.addCleanup(self.idx.close)

    def test_an_inflected_form_matches(self):
        self.idx.index("s", "project", "durable", "run the tests serially")
        self.assertEqual([h.slug for h in self.idx.search("testing")], ["s"])


class AnOldIndexIsRebuilt(unittest.TestCase):
    """An FTS5 table cannot ALTER."""

    def test_opening_an_old_shape_file_gives_the_new_columns(self):
        d = Path(tempfile.mkdtemp(prefix="yvsai-old-"))
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        c = sqlite3.connect(str(d / "index.db"))
        c.executescript(
            "CREATE TABLE pages (slug TEXT PRIMARY KEY, kind TEXT NOT NULL "
            "DEFAULT 'project', tier TEXT NOT NULL DEFAULT 'durable', "
            "scope TEXT NOT NULL DEFAULT '', pinned INTEGER NOT NULL "
            "DEFAULT 0, body TEXT NOT NULL DEFAULT '');"
            "CREATE VIRTUAL TABLE pages_fts USING fts5(slug UNINDEXED, body);"
            "INSERT INTO pages(slug, body) VALUES ('old', 'an old body');"
            "INSERT INTO pages_fts(slug, body) VALUES ('old', 'an old body');"
        )
        c.commit()
        c.close()
        idx = MemoryIndex(d / "index.db")
        self.addCleanup(idx.close)
        idx.index("n", "project", "durable", "body", description="proxy")
        self.assertEqual([h.slug for h in idx.search("proxy")], ["n"])
