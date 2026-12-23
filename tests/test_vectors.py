"""Vectors beside the FTS table, cosine in pure Python."""

from __future__ import annotations

import shutil
import tempfile
import unittest
from pathlib import Path

from yvsai.store.memory_index import MemoryIndex
from yvsai.store.vectors import VectorIndex, cosine, normalise


class Arithmetic(unittest.TestCase):
    def test_normalise_gives_unit_length(self):
        v = normalise([3.0, 4.0])
        self.assertAlmostEqual(v[0], 0.6, places=6)
        self.assertAlmostEqual(v[1], 0.8, places=6)

    def test_a_zero_vector_stays_zero(self):
        self.assertEqual(normalise([0.0, 0.0]), [0.0, 0.0])

    def test_cosine_of_orthogonal_is_zero_and_of_self_is_one(self):
        self.assertAlmostEqual(cosine([1.0, 0.0], [0.0, 1.0]), 0.0)
        self.assertAlmostEqual(cosine([2.0, 0.0], [5.0, 0.0]), 1.0)


class StoredVectorsRoundTrip(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="yvsai-vec-"))
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)
        self.idx = MemoryIndex(self.dir / "index.db")
        self.addCleanup(self.idx.close)
        self.vx = VectorIndex(self.dir / "index.db")
        self.addCleanup(self.vx.close)
        for slug in ("a", "b", "c", "north", "east", "ne", "gone", "pin"):
            self.idx.index(slug, "project", "durable", f"body of {slug}")

    def test_put_then_get_is_unit_length(self):
        self.vx.put("a", "1", "m", [3.0, 4.0])
        got = self.vx.get("a")
        self.assertEqual((got.version, got.model), ("1", "m"))
        self.assertAlmostEqual(got.vec[0], 0.6, places=5)
        self.assertEqual(self.vx.count("m"), 1)

    def test_stale_names_missing_and_moved(self):
        # `parts=[]`: a page whose parts are known (none). A head
        # stored alone is stale until the pass embeds the rest.
        self.vx.put("a", "1", "m", [1.0, 0.0], parts=[])
        self.vx.put("b", "2", "m", [1.0, 0.0], parts=[])
        self.vx.put("c", "1", "old", [1.0, 0.0], parts=[])
        marks = {"a": "1", "b": "3", "c": "1", "d": "1"}
        self.assertEqual(self.vx.stale(marks, "m"), ["b", "c", "d"])

    def test_search_orders_by_cosine_and_excludes(self):
        self.vx.put("north", "1", "m", [0.0, 1.0])
        self.vx.put("east", "1", "m", [1.0, 0.0])
        self.vx.put("ne", "1", "m", [1.0, 1.0])
        got = self.vx.search([0.0, 1.0], "m", exclude={"north"})
        self.assertEqual([h.slug for h in got], ["ne", "east"])
        self.assertAlmostEqual(got[0].score, 0.7071, places=3)

    def test_another_models_vectors_are_not_searched(self):
        self.vx.put("north", "1", "m", [0.0, 1.0])
        self.vx.put("east", "1", "other", [0.0, 1.0])
        self.assertEqual(
            [h.slug for h in self.vx.search([0.0, 1.0], "m")], ["north"]
        )

    def test_a_tombstoned_page_does_not_come_back_by_vector(self):
        self.vx.put("gone", "1", "m", [0.0, 1.0])
        self.vx.put("north", "1", "m", [0.0, 1.0])
        self.idx.tombstone("gone")
        self.assertEqual(
            [h.slug for h in self.vx.search([0.0, 1.0], "m")], ["north"]
        )

    def test_a_deleted_page_does_not_come_back_by_vector(self):
        self.vx.put("gone", "1", "m", [0.0, 1.0])
        self.idx.remove("gone")
        self.assertEqual(self.vx.search([0.0, 1.0], "m"), [])
        # And the orphaned row is cleaned on the next `prune`.
        self.assertEqual(self.vx.prune(), ["gone"])
        self.assertIsNone(self.vx.get("gone"))

    def test_a_hit_says_whether_its_page_is_pinned(self):
        self.vx.put("pin", "1", "m", [0.0, 1.0])
        self.idx.set_pinned("pin", True)
        (hit,) = self.vx.search([0.0, 1.0], "m")
        self.assertTrue(hit.pinned)

    def test_remove_drops_the_row(self):
        self.vx.put("a", "1", "m", [1.0, 0.0])
        self.vx.remove("a")
        self.assertIsNone(self.vx.get("a"))

    def test_it_shares_the_fts_file(self):
        self.vx.put("a", "1", "m", [1.0])
        self.assertIn("a", [h.slug for h in self.idx.search("body")])
        self.assertEqual(self.vx.get("a").model, "m")


class NamedTexts(unittest.TestCase):
    """A second table for texts that are not pages keyed by namespace and the
    text's own digest, so a changed description is stale and an unchanged one
    is never re-embedded."""

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="yvsai-txt-"))
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)
        self.vx = VectorIndex(self.dir / "index.db")
        self.addCleanup(self.vx.close)

    def test_put_then_search_within_a_namespace(self):
        self.vx.put_text("tools", "grep", "d1", "m", [0.0, 1.0])
        self.vx.put_text("tools", "bash", "d2", "m", [1.0, 0.0])
        self.vx.put_text("skills", "grep", "d1", "m", [0.0, 1.0])
        got = self.vx.search_texts("tools", [0.0, 1.0], "m")
        self.assertEqual([h.slug for h in got], ["grep", "bash"])
        self.assertEqual(
            [h.slug for h in self.vx.search_texts("skills", [0.0, 1.0], "m")],
            ["grep"],
        )

    def test_stale_names_missing_changed_and_other_model(self):
        self.vx.put_text("tools", "a", "d1", "m", [1.0])
        self.vx.put_text("tools", "b", "d2", "m", [1.0])
        self.vx.put_text("tools", "c", "d3", "old", [1.0])
        wanted = {"a": "d1", "b": "d9", "c": "d3", "d": "d4"}
        self.assertEqual(
            self.vx.stale_texts("tools", wanted, "m"), ["b", "c", "d"]
        )

    def test_drop_removes_keys_no_longer_wanted(self):
        self.vx.put_text("tools", "a", "d1", "m", [1.0])
        self.vx.put_text("tools", "b", "d2", "m", [1.0])
        self.vx.drop_texts("tools", keep={"a"})
        self.assertEqual(
            [h.slug for h in self.vx.search_texts("tools", [1.0], "m")], ["a"]
        )


if __name__ == "__main__":
    unittest.main()
