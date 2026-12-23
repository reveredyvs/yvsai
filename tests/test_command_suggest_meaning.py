"""An unknown command word or a typed intent is answered with the command
nearest by meaning, after edit distance has had its say.
"""

from __future__ import annotations

import os
import tempfile
import unittest

os.environ.setdefault("YVSAI_HOME", tempfile.mkdtemp())

import yvsai.commands as C  # noqa: E402
from yvsai.store.vectors import VecHit  # noqa: E402


class TheCorpus(unittest.TestCase):
    def test_every_command_and_verb_has_a_text(self):
        C.load()
        texts = C.command_texts()
        self.assertIn("/jobs", texts)
        self.assertIn("/jobs all", texts)
        self.assertTrue(len(texts["/jobs all"]) >= 25)
        self.assertNotIn("/q", texts)  # an alias is not a second row


class Suggesting(unittest.TestCase):
    def test_the_nearest_above_the_floor_are_offered(self):
        rank = lambda ns, qvec, limit=10: [  # noqa: E731
            VecHit("/jobs", 0.62),
            VecHit("/agents list", 0.55),
            VecHit("/skin", 0.20),
        ]
        self.assertEqual(
            C.suggest_by_meaning(rank, [1.0]), ["/jobs", "/agents list"]
        )

    def test_nothing_without_a_vector_or_below_the_floor(self):
        rank = lambda ns, qvec, limit=10: [VecHit("/jobs", 0.2)]  # noqa: E731
        self.assertEqual(C.suggest_by_meaning(rank, [1.0]), [])
        self.assertEqual(C.suggest_by_meaning(rank, None), [])

    def test_edit_distance_still_answers_a_typo_first(self):
        C.load()
        self.assertEqual(C.suggest("confg")[:1], ["config"])


class TheAppUsesIt(unittest.TestCase):
    def test_the_unknown_command_branch_asks_by_meaning(self):
        import inspect

        from yvsai import app as A

        src = inspect.getsource(A)
        self.assertIn("suggest_by_meaning(", src)
        self.assertIn("by meaning", src)


if __name__ == "__main__":
    unittest.main()
