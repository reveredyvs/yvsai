"""A strong match to a skill's one-line description becomes one note."""

from __future__ import annotations

import os
import tempfile
import unittest

os.environ.setdefault("YVSAI_HOME", tempfile.mkdtemp())

from yvsai.core import embeddings as S  # noqa: E402
from yvsai.core import harness, provenance  # noqa: E402
from yvsai.store.vectors import VecHit  # noqa: E402


class _Skill:
    def __init__(self, name, description):
        self.name = name
        self.description = description


class TheNote(unittest.TestCase):
    def test_it_names_the_skill_and_the_way_to_read_it(self):
        note = harness.skill_nudge("brainstorm")
        self.assertTrue(note.startswith("<system_note_"))
        body = provenance.unharness(note)
        self.assertIn("brainstorm", body)
        self.assertIn('skill_load("brainstorm")', body)
        self.assertLess(len(body), 300)

    def test_it_names_no_vendor(self):
        low = harness.skill_nudge("x").lower()
        for word in ("claude", "openai", "anthropic", "gpt"):
            self.assertNotIn(word, low)


class Picking(unittest.TestCase):
    def test_texts_are_name_to_description(self):
        idx = {"a": _Skill("a", "plan a feature"), "b": _Skill("b", "")}
        self.assertEqual(S.skill_texts(idx), {"a": "plan a feature", "b": ""})

    def test_the_nearest_above_the_floor_once_per_session(self):
        nudged = set()
        rank = lambda ns, qvec, limit=10: [VecHit("a", 0.6), VecHit("b", 0.5)]  # noqa: E731
        self.assertEqual(S.pick_skill(rank, [1.0], nudged), "a")
        self.assertEqual(nudged, {"a"})
        # The same skill again is not named twice; the next one can be.
        self.assertEqual(S.pick_skill(rank, [1.0], nudged), "b")
        self.assertEqual(S.pick_skill(rank, [1.0], nudged), "")

    def test_below_the_floor_nothing(self):
        rank = lambda ns, qvec, limit=10: [VecHit("a", 0.3)]  # noqa: E731
        self.assertEqual(S.pick_skill(rank, [1.0], set()), "")

    def test_no_vector_nothing(self):
        rank = lambda ns, qvec, limit=10: [VecHit("a", 0.9)]  # noqa: E731
        self.assertEqual(S.pick_skill(rank, None, set()), "")


class TheTurnLoop(unittest.TestCase):
    def test_the_nudge_rides_the_turn_after_the_vector(self):
        import inspect

        from yvsai.core.session import Session

        src = inspect.getsource(Session._send)
        self.assertIn("skill_nudge(", src)
        self.assertLess(src.index("turn_vector("), src.index("skill_nudge("))


if __name__ == "__main__":
    unittest.main()
