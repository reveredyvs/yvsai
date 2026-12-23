"""A long page is embedded in parts, and scores by its best one."""

from __future__ import annotations

import shutil
import sqlite3
import tempfile
import unittest
from pathlib import Path

from yvsai.backend import embedder as E
from yvsai.store.memory_index import MemoryIndex
from yvsai.store.vectors import VectorIndex

E.PORT = 18090  # see tests/test_embedder.py
from yvsai.core import embeddings as S  # noqa: E402
from yvsai.store.memory_pages import Memory  # noqa: E402
from tests.test_embedder import bag, fake_launch_factory  # noqa: E402


def _para(word: str, n: int) -> str:
    return " ".join(f"{word}{i}" for i in range(n))


def _long_body(tail: str) -> str:
    """A head of filler paragraphs past `HEAD_CHARS`, then `tail`."""
    paras = []
    while sum(len(p) + 2 for p in paras) < E.HEAD_CHARS + 200:
        paras.append(_para("filler", 40))
    return "\n\n".join([*paras, tail])


class ThePartsOfAPage(unittest.TestCase):
    def test_a_short_page_is_its_head_alone(self):
        self.assertEqual(
            E.page_parts("about it", "a short body"),
            [E.page_text("about it", "a short body")],
        )

    def test_the_first_part_is_the_head_unchanged(self):
        body = _long_body("the proxy port is 3010")
        parts = E.page_parts("deploy notes", body)
        self.assertGreater(len(parts), 1)
        self.assertEqual(parts[0], E.page_text("deploy notes", body))

    def test_every_later_part_says_which_page_it_is(self):
        body = _long_body("the proxy port is 3010")
        for part in E.page_parts("deploy notes", body)[1:]:
            self.assertTrue(part.startswith("deploy notes\n"), part[:40])

    def test_the_tail_is_in_a_part_whole(self):
        tail = "the proxy port is 3010 and the pool refreshes nightly"
        parts = E.page_parts("deploy notes", _long_body(tail))
        self.assertTrue(any(tail in p for p in parts[1:]))

    def test_a_part_starts_at_a_paragraph_and_fits_the_window(self):
        body = "\n\n".join(_para(f"w{j}x", 30) for j in range(40))
        parts = E.page_parts("d", body)
        for part in parts[1:]:
            chunk = part.split("\n", 1)[1]
            self.assertLessEqual(len(chunk), E.HEAD_CHARS)
            self.assertIn(f"\n\n{chunk.split(' ', 1)[0]} ", f"\n\n{body}")

    def test_a_paragraph_longer_than_a_part_is_cut_hard(self):
        body = _long_body(_para("huge", 600))
        parts = E.page_parts("d", body)
        for part in parts[1:]:
            self.assertLessEqual(len(part.split("\n", 1)[1]), E.HEAD_CHARS)

    def test_a_page_has_at_most_max_parts(self):
        body = "\n\n".join(_para(f"p{j}y", 60) for j in range(200))
        self.assertEqual(len(E.page_parts("d", body)), E.MAX_PARTS)


class _Index(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="yvsai-parts-"))
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)
        self.idx = MemoryIndex(self.dir / "index.db")
        self.addCleanup(self.idx.close)
        self.vx = VectorIndex(self.dir / "index.db")
        self.addCleanup(self.vx.close)
        for slug in ("long", "short"):
            self.idx.index(slug, "project", "durable", f"body of {slug}")


class APageScoresByItsBestPart(_Index):
    def test_a_query_near_a_part_finds_the_page(self):
        self.vx.put("long", "1", "m", [1.0, 0.0, 0.0], parts=[[0.0, 1.0, 0.0]])
        self.vx.put("short", "1", "m", [0.6, 0.8, 0.0], parts=[])
        got = self.vx.search([0.0, 1.0, 0.0], "m")
        self.assertEqual([h.slug for h in got], ["long", "short"])
        self.assertAlmostEqual(got[0].score, 1.0, places=4)

    def test_the_head_still_counts(self):
        self.vx.put("long", "1", "m", [1.0, 0.0, 0.0], parts=[[0.0, 1.0, 0.0]])
        (hit,) = [
            h for h in self.vx.search([1.0, 0.0, 0.0], "m") if h.slug == "long"
        ]
        self.assertAlmostEqual(hit.score, 1.0, places=4)

    def test_a_head_put_again_drops_the_old_parts(self):
        self.vx.put("long", "1", "m", [1.0, 0.0, 0.0], parts=[[0.0, 1.0, 0.0]])
        self.vx.put("long", "2", "m", [1.0, 0.0, 0.0])
        (hit,) = [
            h for h in self.vx.search([0.0, 1.0, 0.0], "m") if h.slug == "long"
        ]
        self.assertAlmostEqual(hit.score, 0.0, places=4)
        self.assertEqual(self.vx.get_parts("long"), [])

    def test_the_parts_read_back(self):
        self.vx.put(
            "long", "1", "m", [1.0, 0.0], parts=[[0.0, 2.0], [3.0, 4.0]]
        )
        got = self.vx.get_parts("long")
        self.assertEqual(len(got), 2)
        self.assertAlmostEqual(got[1][0], 0.6, places=5)

    def test_remove_and_prune_take_the_parts_too(self):
        self.vx.put("long", "1", "m", [1.0, 0.0], parts=[[0.0, 1.0]])
        self.vx.put("short", "1", "m", [1.0, 0.0], parts=[[0.0, 1.0]])
        self.vx.remove("long")
        self.assertEqual(self.vx.get_parts("long"), [])
        self.idx.remove("short")
        self.vx.prune()
        self.assertEqual(self.vx.get_parts("short"), [])


class APageWhosePartsAreUnknownIsStale(_Index):
    def test_a_head_alone_is_stale_and_a_page_with_its_parts_is_not(self):
        self.vx.put("long", "1", "m", [1.0, 0.0])
        self.vx.put("short", "1", "m", [1.0, 0.0], parts=[])
        marks = {"long": "1", "short": "1"}
        self.assertEqual(self.vx.stale(marks, "m"), ["long"])

    def test_a_store_from_before_the_parts_is_migrated_and_re_embedded(self):
        self.vx.close()
        old = self.dir / "old.db"
        c = sqlite3.connect(old)
        c.executescript(
            "CREATE TABLE vectors (slug TEXT PRIMARY KEY, version TEXT "
            "NOT NULL DEFAULT '1', model TEXT NOT NULL DEFAULT '', dims "
            "INTEGER NOT NULL DEFAULT 0, vec BLOB NOT NULL);"
        )
        c.execute(
            "INSERT INTO vectors VALUES ('long', '1', 'm', 2, ?)",
            (b"\x00\x00\x80?\x00\x00\x00\x00",),
        )
        c.commit()
        c.close()
        vx = VectorIndex(old)
        self.addCleanup(vx.close)
        self.assertEqual(vx.stale({"long": "1"}, "m"), ["long"])
        self.assertIsNotNone(vx.get("long"))


class AWriterThatKnowsNothingOfPartsLeavesThemStale(_Index):
    """A terminal still running the code from before the parts rewrites a
    page's head and version with an upsert that never names the parts column.
    """

    def _old_writer_put(self, slug, version):
        # The one-vector code's own statement, byte for byte.
        self.vx._conn().execute(
            "INSERT INTO vectors (slug, version, model, dims, vec) "
            "VALUES (?,?,?,?,?) ON CONFLICT(slug) DO UPDATE SET "
            "version=excluded.version, model=excluded.model, "
            "dims=excluded.dims, vec=excluded.vec",
            (slug, version, "m", 3, b"\x00\x00\x80?" + b"\x00" * 8),
        )
        self.vx._conn().commit()

    def test_the_page_is_stale_again(self):
        self.vx.put("long", "1", "m", [1.0, 0.0, 0.0], parts=[[0.0, 1.0, 0.0]])
        self._old_writer_put("long", "2")
        self.assertEqual(self.vx.stale({"long": "2"}, "m"), ["long"])

    def test_its_old_parts_do_not_score(self):
        self.vx.put("long", "1", "m", [1.0, 0.0, 0.0], parts=[[0.0, 1.0, 0.0]])
        self._old_writer_put("long", "2")
        (hit,) = [
            h for h in self.vx.search([0.0, 1.0, 0.0], "m") if h.slug == "long"
        ]
        self.assertAlmostEqual(hit.score, 0.0, places=4)


class APruneWithNothingToDoWritesNothing(_Index):
    """`prune` runs on every turn whose page pass finds nothing stale, and the
    index is one file every process in a project shares."""

    def test_it_does_not_wait_on_another_writer(self):
        import time

        self.vx.put("long", "1", "m", [1.0, 0.0], parts=[[0.0, 1.0]])
        other = sqlite3.connect(self.dir / "index.db", timeout=0.1)
        self.addCleanup(other.close)
        other.execute("BEGIN IMMEDIATE")
        t0 = time.monotonic()
        self.assertEqual(self.vx.prune(), [])
        self.assertLess(time.monotonic() - t0, 1.0)
        other.rollback()

    def test_orphaned_parts_still_go(self):
        self.vx.put("long", "1", "m", [1.0, 0.0], parts=[[0.0, 1.0]])
        self.vx._conn().execute("DELETE FROM vectors WHERE slug='long'")
        self.vx._conn().commit()
        self.vx.prune()
        self.assertEqual(self.vx.get_parts("long"), [])


def _store(tmp: Path) -> Memory:
    mem = Memory(
        global_dir=tmp / "g",
        project_dir=tmp / "p",
        index_path=tmp / "index.db",
        scope="proj",
    )
    mem.write(
        "project",
        "durable",
        _long_body("the proxy port is set on the host"),
        name="deploy-notes",
        description="booking notes",
    )
    mem.write(
        "project",
        "durable",
        "the cached price is served first\n\nwhy: the api is slow",
        name="cached-price",
        description="cached price",
    )
    return mem


class ThePassEmbedsTheParts(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="yvsai-parts-pass-"))
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)
        self.mem = _store(self.dir)
        self.addCleanup(self.mem.close)
        self.launch = fake_launch_factory()
        self.emb = E.Embedder(launch=self.launch, installed=lambda: True)
        self.addCleanup(self.emb.stop)
        self.svc = S.Embeddings.open(
            self.mem,
            {"embeddings": True},
            self.dir / "index.db",
            embedder=self.emb,
            installed=lambda: True,
            binary=lambda: Path("/bin/true"),
        )
        self.addCleanup(self.svc.close)

    def _pass(self):
        th = self.svc.index_pages()
        if th is not None:
            th.join(10)

    def test_words_past_the_head_find_the_page(self):
        self.svc.turn_vector("warm up")
        self._pass()
        hits = self.svc.rank(bag("proxy port"))
        self.assertEqual(hits[0].slug, "deploy-notes")
        self.assertGreater(hits[0].score, 0.5)

    def test_a_second_pass_has_nothing_to_do(self):
        self.svc.turn_vector("warm up")
        self._pass()
        self.assertIsNone(self.svc.index_pages())

    def test_a_write_leaves_the_parts_for_the_next_pass(self):
        self.svc.turn_vector("warm up")
        self._pass()
        self.mem.write(
            "project",
            "durable",
            _long_body("the booking calendar is the widget tests"),
            name="deploy-notes",
            description="booking notes",
        )
        th = self.svc.index_pages()
        self.assertIsNotNone(th, "the rewritten page's parts were never asked")
        th.join(10)
        hits = self.svc.rank(bag("calendar widget tests"))
        self.assertEqual(hits[0].slug, "deploy-notes")


if __name__ == "__main__":
    unittest.main()
