"""Anti-rot: decay, access-reinforcement, and the sweep."""

from __future__ import annotations

import shutil
import tempfile
import unittest
from pathlib import Path

from yvsai.store.memory_index import MemoryIndex, decay_score


class DecayMath(unittest.TestCase):
    def test_more_uses_scores_higher(self):
        few = decay_score(salience=1.0, uses=0, age_days=1, idle_days=1)
        many = decay_score(salience=1.0, uses=20, age_days=1, idle_days=1)
        self.assertGreater(many, few)

    def test_older_scores_lower(self):
        young = decay_score(salience=1.0, uses=1, age_days=1, idle_days=1)
        old = decay_score(salience=1.0, uses=1, age_days=200, idle_days=200)
        self.assertGreater(young, old)

    def test_recent_access_scores_higher_than_stale(self):
        fresh = decay_score(salience=1.0, uses=5, age_days=30, idle_days=1)
        stale = decay_score(salience=1.0, uses=5, age_days=30, idle_days=90)
        self.assertGreater(fresh, stale)


class ReinforceAndSweep(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="yvsai-decay-"))
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)
        self.idx = MemoryIndex(self.dir / "index.db")
        self.addCleanup(self.idx.close)
        self.t0 = 1_000_000.0

    def test_reinforce_bumps_uses(self):
        self.idx.index("a", "fact", "episodic", "body", now=self.t0)
        self.idx.reinforce("a", now=self.t0 + 100)
        self.assertEqual(self.idx.dynamics("a").uses, 1)

    def test_reinforce_is_throttled_within_a_minute(self):
        self.idx.index("a", "fact", "episodic", "body", now=self.t0)
        self.idx.reinforce("a", now=self.t0 + 100)
        self.idx.reinforce("a", now=self.t0 + 110)  # <60s later, ignored
        self.assertEqual(self.idx.dynamics("a").uses, 1)

    def test_sweep_tombstones_a_cold_durable_page(self):
        """Everything unpinned fades."""
        self.idx.index("cold", "fact", "durable", "body", now=self.t0)
        year_later = self.t0 + 365 * 86400
        swept = self.idx.sweep(now=year_later, cold_threshold=0.2)
        self.assertIn("cold", swept)
        self.assertEqual(self.idx.search("body"), [])

    def test_an_unread_page_lasts_about_eighty_days(self):
        """The number the knobs imply, pinned so a change to them is a
        decision: salience 1.0 at LAMBDA 0.02 falls under 0.2 after ln(5)/0.02
        ≈ 80 days with no reads."""
        self.idx.index("p", "fact", "durable", "body", now=self.t0)
        self.assertEqual(
            self.idx.sweep(now=self.t0 + 70 * 86400, cold_threshold=0.2), []
        )
        self.assertEqual(
            self.idx.sweep(now=self.t0 + 90 * 86400, cold_threshold=0.2),
            ["p"],
        )

    def test_sweep_drops_an_expired_page_regardless_of_tier(self):
        self.idx.index(
            "e",
            "fact",
            "durable",
            "body",
            now=self.t0,
            expires_at=self.t0 + 10,
        )
        swept = self.idx.sweep(now=self.t0 + 100)
        self.assertIn("e", swept)

    def test_sweep_keeps_an_unexpired_page(self):
        self.idx.index(
            "e",
            "fact",
            "durable",
            "body",
            now=self.t0,
            expires_at=self.t0 + 1e9,
        )
        self.assertNotIn("e", self.idx.sweep(now=self.t0 + 100))

    def test_sweep_drops_a_session_page_from_a_past_session(self):
        # A session-tier page must not outlive its session. sweep drops
        # one created before the current session's start.
        self.idx.index("s", "fact", "session", "body", now=self.t0)
        swept = self.idx.sweep(now=self.t0 + 100, session_floor=self.t0 + 50)
        self.assertIn("s", swept)

    def test_sweep_keeps_a_session_page_from_this_session(self):
        self.idx.index("s", "fact", "session", "body", now=self.t0 + 60)
        swept = self.idx.sweep(now=self.t0 + 100, session_floor=self.t0 + 50)
        self.assertNotIn("s", swept)

    def test_sweep_spares_a_pinned_page_and_a_read_one(self):
        self.idx.index(
            "pin", "fact", "durable", "body", pinned=True, now=self.t0
        )
        self.idx.index("read", "fact", "durable", "body", now=self.t0)
        year_later = self.t0 + 365 * 86400
        for i in range(6):
            self.idx.reinforce("read", now=year_later - (6 - i) * 86400)
        swept = self.idx.sweep(now=year_later, cold_threshold=0.2)
        self.assertNotIn("read", swept)
        self.assertNotIn("pin", swept)


if __name__ == "__main__":
    unittest.main()


class OnlyADeliberateReadReinforces(unittest.TestCase):
    """`uses` is what keeps a page alive, so it has to mean something."""

    def setUp(self):
        import shutil
        import tempfile
        from pathlib import Path

        from yvsai.store.memory_pages import Memory

        self.dir = Path(tempfile.mkdtemp(prefix="yvsai-uses-"))
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)
        self.mem = Memory(
            global_dir=self.dir / "g",
            project_dir=self.dir / "p",
            index_path=self.dir / "index.db",
            scope="proj",
        )
        self.addCleanup(self.mem.close)
        self.mem.write("fact", "durable", "the proxy port is 8080", name="a")

    def uses(self):
        return self.mem.index.dynamics("a").uses

    def test_a_search_hit_does_not_count(self):
        self.mem.search("proxy port")
        self.assertEqual(self.uses(), 0)

    def test_an_injection_does_not_count(self):
        self.mem.retrieve("proxy port 8080", k=2, gated=True)
        self.assertEqual(self.uses(), 0)

    def test_opening_the_page_counts(self):
        from yvsai.tools.pages_tools import PageRead

        PageRead(self.mem).run(name="a")
        self.assertEqual(self.uses(), 1)

    def test_a_helpful_verdict_counts(self):
        self.mem.feedback("a", "helpful")
        self.assertEqual(self.uses(), 1)
