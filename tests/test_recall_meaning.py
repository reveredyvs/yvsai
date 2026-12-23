"""Session search finds a conversation by meaning, after the substring hits."""

from __future__ import annotations

import os
import tempfile
import unittest
import uuid

os.environ.setdefault("YVSAI_HOME", tempfile.mkdtemp())

from yvsai.store.db import db  # noqa: E402
from yvsai.store.vectors import VecHit  # noqa: E402
from yvsai.tools import recall as R  # noqa: E402


class ByMeaning(unittest.TestCase):
    def setUp(self):
        self.scope = f"rm-{uuid.uuid4().hex[:8]}"
        self.db = db()
        self.a = self.db.new_session(model="m", scope=self.scope)
        self.db.add_message(
            self.a,
            0,
            "user",
            "<user_message_a1>\nwhy is the proxy slow\n</user_message_a1>",
        )
        self.db.set_title(self.a, "proxy latency")
        self.b = self.db.new_session(model="m", scope=self.scope)
        self.db.add_message(
            self.b,
            0,
            "user",
            "<user_message_b1>\nthe gateway forwards guests\n</user_message_b1>",
        )
        self.db.set_title(self.b, "guest routing")
        real_here = R._here
        R._here = lambda: self.scope
        self.addCleanup(setattr, R, "_here", real_here)
        self.addCleanup(setattr, R.SessionSearch, "rank", None)
        self.addCleanup(setattr, R.SessionSearch, "query_vector", None)

    def test_without_the_hook_substring_only(self):
        out = R.SessionSearch().run(query="proxy")
        self.assertIn(f"#{self.a}", out)
        self.assertNotIn(f"#{self.b}", out)
        self.assertNotIn("by meaning", out)

    def test_a_session_found_only_by_meaning_is_listed_after_and_marked(self):
        R.SessionSearch.query_vector = staticmethod(lambda q: [1.0])
        R.SessionSearch.rank = staticmethod(
            lambda ns, qvec, limit=10: [
                VecHit(str(self.b), 0.61),
                VecHit(str(self.a), 0.55),
            ]
        )
        out = R.SessionSearch().run(query="proxy")
        lines = [ln for ln in out.splitlines() if ln.startswith("#")]
        self.assertEqual(lines[0].split()[0], f"#{self.a}")
        self.assertEqual(lines[1].split()[0], f"#{self.b}")
        self.assertIn("by meaning", lines[1])
        self.assertNotIn("by meaning", lines[0])

    def test_below_the_floor_nothing_is_added(self):
        R.SessionSearch.query_vector = staticmethod(lambda q: [1.0])
        R.SessionSearch.rank = staticmethod(
            lambda ns, qvec, limit=10: [VecHit(str(self.b), 0.2)]
        )
        out = R.SessionSearch().run(query="proxy")
        self.assertNotIn(f"#{self.b}", out)

    def test_the_corpus_is_title_and_first_turn(self):
        texts = R.session_texts(self.scope, limit=50)
        self.assertIn("proxy latency", texts[str(self.a)])
        self.assertIn("why is the proxy slow", texts[str(self.a)])
        self.assertNotIn("user_message", texts[str(self.a)])


if __name__ == "__main__":
    unittest.main()
