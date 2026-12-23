"""Memory on the turn's vector: gate and rerank over FTS, search reordered, a
paraphrase superseded, and nothing changed without one.
"""

from __future__ import annotations

import inspect
import os
import re
import shutil
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("YVSAI_HOME", tempfile.mkdtemp())

from yvsai.backend import embedder as E  # noqa: E402
from yvsai.store import memory_pages as MP  # noqa: E402
from yvsai.store.memory_pages import Memory  # noqa: E402
from yvsai.store.vectors import VectorIndex  # noqa: E402

DIMS = 36  # four topic axes, then thirty-two word buckets
_TOPIC_AXIS = {
    "cuda": 0,
    "gpu": 0,
    "proxy": 1,
    "gateway": 1,
    "tests": 2,
    "suite": 2,
    "chimes": 3,
}


def _axis(i: int) -> list[float]:
    v = [0.0] * DIMS
    v[i] = 1.0
    return v


TOPICS = {word: _axis(i) for word, i in _TOPIC_AXIS.items()}


def fake_embed(text: str):
    """The topic vector of the first topic word in the text."""
    low = str(text).lower()
    for word, vec in TOPICS.items():
        if word in low:
            return list(vec)
    v = [0.0] * DIMS
    for word in set(re.findall(r"[a-z0-9]+", low)):
        v[4 + sum(map(ord, word)) % 32] = 1.0
    return v


class _Store(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="yvsai-mv-"))
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)
        self.mem = Memory(
            global_dir=self.dir / "g",
            project_dir=self.dir / "p",
            index_path=self.dir / "index.db",
            scope="proj",
        )
        self.addCleanup(self.mem.close)
        # The pages, written BEFORE the vectors attach: the keyword
        # path is the control, so the store is the same one either way.
        self.write("cuda-build", "the build needs CUDA 12.4\n\nwhy: torch")
        self.write("proxy-port", "the proxy runs on 8319\n\nwhy: the gateway")
        self.write("run-tests", "run the tests with make test\n\nwhy: -t .")
        self.write("chimes", "the three chimes are in C sharp\n\nwhy: taste")
        for i in range(6):  # fillers, so bm25's idf is not zero
            self.write(f"filler-{i}", f"note number {i} about widgets\n\nwhy")

    def write(self, name, body):
        self.mem.write("project", "durable", body, name=name)

    def attach(self):
        vx = VectorIndex(self.dir / "index.db")
        self.addCleanup(vx.close)
        self.mem.vectors = vx
        self.mem.vector_model = E.MODEL_ID
        self.mem.embed_text = fake_embed
        for slug in self.mem.live_slugs():
            page = self.mem.read(slug)
            vx.put(slug, "1", E.MODEL_ID, fake_embed(page.body))
        return vx


class RetrieveOnTheVector(_Store):
    def test_without_a_vector_nothing_changes(self):
        before = [h.slug for h in self.mem.retrieve("proxy 8319", gated=True)]
        self.attach()
        after = [h.slug for h in self.mem.retrieve("proxy 8319", gated=True)]
        self.assertEqual(before, after)
        self.assertEqual(after, ["proxy-port"])

    def test_a_page_only_the_vector_finds_rides_after_the_keyword_hits(self):
        """ "gpu" shares no word with the CUDA page; the vector knows."""
        self.attach()
        keyword = self.mem.retrieve("gpu driver version", gated=True)
        self.assertEqual(keyword, [])
        got = self.mem.retrieve(
            "gpu driver version", gated=True, qvec=fake_embed("gpu")
        )
        self.assertEqual([h.slug for h in got], ["cuda-build"])
        self.assertGreater(got[0].cosine, 0.99)

    def test_below_the_floor_the_vector_adds_nothing(self):
        self.attach()
        old = MP.VEC_FLOOR_ALONE
        MP.VEC_FLOOR_ALONE = 1.01
        self.addCleanup(setattr, MP, "VEC_FLOOR_ALONE", old)
        got = self.mem.retrieve(
            "gpu driver version", gated=True, qvec=fake_embed("gpu")
        )
        self.assertEqual(got, [])

    def test_keyword_hits_in_one_band_are_ordered_by_cosine(self):
        """Two pages tie on the words; the one about the query's topic comes
        first."""
        self.write("tests-behind-proxy", "tests behind the proxy\n\nwhy: a")
        self.write("proxy-for-tests", "proxy for tests, chimes\n\nwhy: b")
        vx = self.attach()
        vx.put("tests-behind-proxy", "1", E.MODEL_ID, TOPICS["tests"])
        vx.put("proxy-for-tests", "1", E.MODEL_ID, TOPICS["proxy"])
        by_words = [
            h.slug for h in self.mem.retrieve("proxy tests", k=2, gated=True)
        ]
        self.assertEqual(
            sorted(by_words), ["proxy-for-tests", "tests-behind-proxy"]
        )
        got = self.mem.retrieve(
            "proxy tests", k=2, gated=True, qvec=TOPICS["proxy"]
        )
        self.assertEqual(got[0].slug, "proxy-for-tests")
        got = self.mem.retrieve(
            "proxy tests", k=2, gated=True, qvec=TOPICS["tests"]
        )
        self.assertEqual(got[0].slug, "tests-behind-proxy")

    def test_a_keyword_hit_the_vector_scores_near_zero_is_dropped(self):
        """The veto, and the reason the vector can raise precision at all: a
        page that shares two words with the turn and is about something else
        scores near zero against it."""
        self.write("chimes-proxy", "proxy tests for the chimes\n\nwhy: c")
        self.write("proxy-for-tests", "proxy for tests, again\n\nwhy: b")
        vx = self.attach()
        vx.put("chimes-proxy", "1", E.MODEL_ID, TOPICS["chimes"])
        vx.put("proxy-for-tests", "1", E.MODEL_ID, TOPICS["proxy"])
        by_words = {
            h.slug for h in self.mem.retrieve("proxy tests", k=2, gated=True)
        }
        self.assertIn("chimes-proxy", by_words)
        got = self.mem.retrieve(
            "proxy tests", k=2, gated=True, qvec=TOPICS["proxy"]
        )
        self.assertNotIn("chimes-proxy", [h.slug for h in got])
        self.assertIn("proxy-for-tests", [h.slug for h in got])
        # Unmeasured is not near zero: a page without a vector stays.
        vx.remove("chimes-proxy")
        got = self.mem.retrieve(
            "proxy tests", k=3, gated=True, qvec=TOPICS["proxy"]
        )
        self.assertIn("chimes-proxy", [h.slug for h in got])

    def test_the_floors_are_the_calibrated_ones(self):
        """Read off the forty verdicts on the replay: at these two floors
        precision at two rose from 0.62 to 0.83 and recall from 0.43 to 0.65.
        """
        self.assertEqual(MP.VEC_FLOOR_ALONE, 0.25)
        self.assertEqual(MP.VEC_FLOOR_VETO, 0.20)

    def test_a_pinned_page_is_still_dropped_for_the_prompt(self):
        self.attach()
        self.mem.pin("cuda-build", True)
        got = self.mem.retrieve(
            "gpu driver", gated=True, unpinned=True, qvec=fake_embed("gpu")
        )
        self.assertEqual(got, [])


class SearchOnTheVector(_Store):
    def test_search_reorders_within_a_band_and_adds_nothing(self):
        self.write("tests-behind-proxy", "tests behind the proxy\n\nwhy: a")
        self.write("proxy-for-tests", "proxy for tests, chimes\n\nwhy: b")
        vx = self.attach()
        vx.put("tests-behind-proxy", "1", E.MODEL_ID, TOPICS["tests"])
        vx.put("proxy-for-tests", "1", E.MODEL_ID, TOPICS["proxy"])
        plain = [h.slug for h in self.mem.search("proxy tests")]
        got = [
            h.slug
            for h in self.mem.search("proxy tests", qvec=TOPICS["proxy"])
        ]
        self.assertEqual(sorted(plain), sorted(got))
        self.assertEqual(got[0], "proxy-for-tests")
        # A page only the vector likes is NOT added by search.
        got = [
            h.slug for h in self.mem.search("gpu driver", qvec=TOPICS["gpu"])
        ]
        self.assertEqual(got, [])


class SupersedeByMeaning(_Store):
    def test_a_paraphrase_with_no_shared_words_is_named(self):
        self.attach()
        # Jaccard over the headline finds nothing: no word in common.
        self.assertIsNone(self._jaccard_only("gpu toolkit twelve point four"))
        near = self.mem.supersedes("gpu toolkit twelve point four")
        self.assertIsNotNone(near)
        self.assertEqual(near[0], "cuda-build")
        self.assertGreaterEqual(near[1], MP.SUPERSEDE_COS)

    def _jaccard_only(self, body):
        embed, self.mem.embed_text = self.mem.embed_text, None
        try:
            return self.mem.supersedes(body)
        finally:
            self.mem.embed_text = embed

    def test_an_unrelated_note_is_not_in_the_way(self):
        self.attach()
        self.assertIsNone(self.mem.supersedes("a note about nothing here"))

    def test_the_named_page_itself_is_not_its_own_predecessor(self):
        self.attach()
        self.assertIsNone(
            self.mem.supersedes(
                "gpu toolkit twelve point four", name="cuda-build"
            )
        )


class TheInjectionPassesItThrough(_Store):
    def test_build_injection_takes_qvec(self):
        from yvsai.core.memory_inject import build_injection

        self.attach()
        block, _seen, shown = build_injection(
            self.mem, "gpu driver version", set(), qvec=fake_embed("gpu")
        )
        self.assertIn("cuda-build", block)
        self.assertIn("cuda-build", shown)

    def test_the_turn_loop_computes_the_vector_before_the_block(self):
        from yvsai.core.session import Session

        src = inspect.getsource(Session._send)
        self.assertIn("turn_vector(", src)
        self.assertLess(
            src.index("turn_vector("), src.index("build_injection(")
        )
        init = inspect.getsource(Session.__init__)
        self.assertIn("Embeddings.open(", init)
        self.assertLess(
            init.index("open_memory("), init.index("Embeddings.open(")
        )


if __name__ == "__main__":
    unittest.main()
