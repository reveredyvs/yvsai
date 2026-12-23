"""A linked page rides along with a recalled one only by meaning, and only one
does.
"""

from __future__ import annotations

import shutil
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.store import memory_pages as MP  # noqa: E402
from yvsai.store.memory_pages import Memory  # noqa: E402
from yvsai.store.vectors import VectorIndex  # noqa: E402

Q = [1.0, 0.0, 0.0]


def _at(cos: float) -> list[float]:
    """A unit vector whose cosine against `Q` is `cos`."""
    return [cos, (1 - cos * cos) ** 0.5, 0.0]


BAND = (MP.VEC_FLOOR_VETO + MP.VEC_FLOOR_ALONE) / 2


class _Store(unittest.TestCase):
    def setUp(self):
        d = Path(tempfile.mkdtemp(prefix="recall-links-"))
        self.addCleanup(shutil.rmtree, d, True)
        self.mem = Memory(
            global_dir=d / "g",
            project_dir=d / "p",
            index_path=d / "index.db",
            scope="links",
        )
        self.addCleanup(self.mem.close)
        self.mem.vectors = VectorIndex(d / "index.db")
        self.mem.vector_model = "fake"
        # Fillers, so bm25 has a corpus to weigh the hit's words in.
        for i in range(4):
            self.page(f"filler-{i}", f"gardening note number {i}")

    def page(self, slug, body, vec=None):
        self.mem.write("project", "durable", body, name=slug)
        if vec is not None:
            self.mem.vectors.put(slug, "1", "fake", vec)

    def hub(self, *links, vec=None):
        body = "deploy the proxy on the build host; see " + ", ".join(
            f"[[{s}]]" for s in links
        )
        self.page("hub", body, vec)

    def slugs(self, qvec=Q):
        return [
            h.slug
            for h in self.mem.retrieve(
                "deploy proxy build host", k=2, graph=True, qvec=qvec
            )
        ]


class ANeighbourIsMeasuredLikeAHit(_Store):
    def test_a_neighbour_far_from_the_turn_stays_out(self):
        self.page("far", "unrelated wording entirely", _at(0.05))
        self.hub("far", vec=_at(0.6))
        self.assertEqual(self.slugs(), ["hub"])

    def test_a_neighbour_near_the_turn_rides_along(self):
        self.page("near", "unrelated wording entirely", _at(BAND))
        self.hub("near", vec=_at(0.6))
        self.assertEqual(self.slugs(), ["hub", "near"])

    def test_the_floor_is_the_one_a_hit_must_clear(self):
        just = MP.VEC_FLOOR_VETO
        self.page("at", "unrelated wording entirely", _at(just + 0.01))
        self.page("under", "other wording again", _at(just - 0.01))
        self.hub("at", "under", vec=_at(0.6))
        self.assertEqual(self.slugs(), ["hub", "at"])

    def test_a_neighbour_with_no_vector_is_measured_now(self):
        self.page("fresh", "unrelated wording entirely")
        self.hub("fresh", vec=_at(0.6))
        asked = []

        def embed(text):
            asked.append(text)
            return _at(0.05)

        self.mem.embed_text = embed
        self.assertEqual(self.slugs(), ["hub"])
        self.assertTrue(asked, "the neighbour was never measured")

    def test_a_neighbour_that_cannot_be_measured_stays_out(self):
        # No vector stored and no hook to make one: with a turn vector
        # the check is asked, and a page it cannot answer for has not
        # passed it.
        self.page("unknown", "unrelated wording entirely")
        self.hub("unknown", vec=_at(0.6))
        self.assertEqual(self.slugs(), ["hub"])

    def test_the_neighbour_carries_its_cosine_onto_the_trace(self):
        self.page("near", "unrelated wording entirely", _at(BAND))
        self.hub("near", vec=_at(0.6))
        self.slugs()
        self.assertAlmostEqual(self.mem.last_scores["near"], BAND, places=3)


class OnlyOneRidesAlong(_Store):
    def test_of_several_that_pass_the_nearest_rides(self):
        self.page("a", "unrelated wording entirely", _at(BAND - 0.02))
        self.page("b", "other wording again", _at(BAND + 0.02))
        self.page("c", "third wording here", _at(BAND))
        self.hub("a", "b", "c", vec=_at(0.6))
        self.assertEqual(self.slugs(), ["hub", "b"])

    def test_without_a_vector_one_rides_and_no_more(self):
        self.page("a", "unrelated wording entirely")
        self.page("b", "other wording again")
        self.hub("a", "b")
        got = self.slugs(qvec=None)
        self.assertEqual(got[0], "hub")
        self.assertEqual(len(got), 2, got)
        self.assertIn(got[1], {"a", "b"})

    def test_graph_off_adds_none(self):
        self.page("near", "unrelated wording entirely", _at(BAND))
        self.hub("near", vec=_at(0.6))
        got = [
            h.slug
            for h in self.mem.retrieve(
                "deploy proxy build host", k=2, graph=False, qvec=Q
            )
        ]
        self.assertEqual(got, ["hub"])


if __name__ == "__main__":
    unittest.main()
