"""Recall on the model's work may bring two pages, when two stand out together."""

from __future__ import annotations

import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.core import memory_inject as M  # noqa: E402
from yvsai.store import memory_pages as MP  # noqa: E402
from yvsai.store.memory_pages import Memory  # noqa: E402
from yvsai.store.vectors import VectorIndex  # noqa: E402

Q = [1.0, 0.0, 0.0]
# Prose long enough to be asked with (`memory_inject.WORK_MIN_CHARS`).
PROSE = (
    "Checking the proxy setup on the build host before I restart the "
    "container and point the client at the new port."
)


def _at(cos: float, side: int = 1) -> list[float]:
    """A unit vector at cosine `cos` to `Q`, leaning to one side so two pages
    at one cosine are still two directions."""
    rest = (1 - cos * cos) ** 0.5
    return [cos, rest, 0.0] if side == 1 else [cos, 0.0, rest]


class _Store(unittest.TestCase):
    def setUp(self):
        d = Path(tempfile.mkdtemp(prefix="recall-pairs-"))
        self.addCleanup(shutil.rmtree, d, True)
        self.mem = Memory(
            global_dir=d / "g",
            project_dir=d / "p",
            index_path=d / "index.db",
            scope="pairs",
        )
        self.addCleanup(self.mem.close)
        self.mem.vectors = VectorIndex(d / "index.db")
        self.mem.vector_model = "fake"

    def page(self, slug, cos, side=1, pin=False):
        self.mem.write(
            "project",
            "durable",
            f"{slug.replace('-', ' ')} is a page",
            name=slug,
            pinned=pin,
        )
        self.mem.vectors.put(slug, "1", "fake", _at(cos, side))

    def work(self, exclude=()):
        return [h.slug for h in M.work_recall(self.mem, Q, exclude=exclude)]


class TwoThatStandOutTogether(_Store):
    def test_a_tied_pair_that_leads_the_rest_is_recalled_whole(self):
        self.page("proxy-setup", 0.62)
        self.page("proxy-pilot", 0.60, side=2)
        self.page("far", 0.30)
        self.assertEqual(self.work(), ["proxy-setup", "proxy-pilot"])

    def test_the_pairs_lead_is_on_the_trace_for_both(self):
        self.page("proxy-setup", 0.62)
        self.page("proxy-pilot", 0.60, side=2)
        self.page("far", 0.30)
        self.work()
        self.assertEqual(
            set(self.mem.last_scores), {"proxy-setup", "proxy-pilot"}
        )
        for slug in ("proxy-setup", "proxy-pilot"):
            self.assertAlmostEqual(self.mem.last_leads[slug], 0.30, places=3)

    def test_a_pair_the_third_page_crowds_is_not_recalled(self):
        self.page("a", 0.62)
        self.page("b", 0.60, side=2)
        self.page("c", 0.55)
        self.assertEqual(self.work(), [])

    def test_the_second_must_clear_the_floor_too(self):
        lo = MP.MEANING_FLOOR
        self.page("a", lo + 0.05)
        self.page("b", lo - 0.02, side=2)
        self.page("far", 0.0)
        self.assertEqual(self.work(), [])

    def test_a_clear_leader_is_still_recalled_alone(self):
        self.page("a", 0.80)
        self.page("b", 0.55, side=2)
        self.page("far", 0.10)
        self.assertEqual(self.work(), ["a"])

    def test_a_second_already_shown_leaves_the_first(self):
        # The pair stands out; the model already holds one half of it.
        self.page("a", 0.62)
        self.page("b", 0.60, side=2)
        self.page("far", 0.30)
        self.assertEqual(self.work(exclude={"b"}), ["a"])

    def test_a_pinned_second_is_in_the_prompt_and_leaves_the_first(self):
        self.page("a", 0.62)
        self.page("b", 0.60, side=2, pin=True)
        self.page("far", 0.30)
        self.assertEqual(self.work(), ["a"])

    def test_the_other_path_keeps_its_one_page_rule(self):
        self.page("a", 0.62)
        self.page("b", 0.60, side=2)
        self.page("far", 0.30)
        self.assertEqual(self.mem.recall_by_meaning(Q), [])


class TheSessionTakesThePair(unittest.TestCase):
    """`Session._work_recall` asks the same door, and its cap is in pages: a
    pair spends both of a turn's `WORK_CAP`, and a pair after one page is cut
    to what is left."""

    def setUp(self):
        self._home = os.environ.get("YVSAI_HOME")
        os.environ["YVSAI_HOME"] = tempfile.mkdtemp()
        self.addCleanup(self._restore)
        from yvsai.core.memory_boot import open_memory
        from yvsai.core.session import Session

        s = Session()
        s.pages_mem = open_memory("pairs")
        self.addCleanup(s.pages_mem.close)
        s.pages_mem.vectors = VectorIndex(s.pages_mem.index.path)
        s.pages_mem.vector_model = "fake"
        for slug, cos, side in (("a", 0.62, 1), ("b", 0.60, 2), ("c", 0.3, 1)):
            s.pages_mem.write(
                "project", "durable", f"{slug} is a page", name=slug
            )
            s.pages_mem.vectors.put(slug, "1", "fake", _at(cos, side))

        class Svc:
            active = True

            def work_vector(inner, text):
                return list(Q)

        s.embeddings = Svc()
        s._retrieval_shown = set()
        s._work_recalled = 0
        self.s = s

    def _restore(self):
        if self._home is None:
            os.environ.pop("YVSAI_HOME", None)
        else:
            os.environ["YVSAI_HOME"] = self._home

    def test_a_round_carries_both_pages(self):
        block = self.s._work_recall(PROSE)
        self.assertIn("- a:", block)
        self.assertIn("- b:", block)
        self.assertEqual(self.s._work_recalled, 2)

    def test_a_pair_after_one_page_is_cut_to_the_cap(self):
        self.s._work_recalled = M.WORK_CAP - 1
        block = self.s._work_recall(PROSE)
        self.assertIn("- a:", block)
        self.assertNotIn("- b:", block)
        self.assertEqual(self.s._work_recalled, M.WORK_CAP)
        self.assertNotIn("b", self.s._retrieval_shown)


if __name__ == "__main__":
    unittest.main()
