"""A child that finishes has to reach the conversation that asked."""

from __future__ import annotations

import inspect
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))


class TheWatcherAsksForTheTruth(unittest.TestCase):
    def _loop(self) -> str:
        from yvsai.app import Repl

        return inspect.getsource(Repl.watch_agents)

    def test_it_does_not_read_the_cached_count(self):
        self.assertNotIn(
            "agents_running(",  # the call; the comment beside it may name it
            self._loop(),
            "the exit condition reads a value the status bar keeps warm and "
            "up to a second stale",
        )

    def test_it_counts_directly(self):
        self.assertIn("_count_agents()", self._loop())

    def test_the_bar_still_uses_the_cache(self):
        """The cache is right for its own caller."""
        from yvsai.ui import status

        self.assertIn(
            "parent.agents_running(app)", inspect.getsource(status.toolbar)
        )


class AStaleCacheCannotHideAChild(unittest.TestCase):
    def test_the_uncached_count_sees_what_the_cache_missed(self):
        import time as _t

        from yvsai.app import Repl
        from yvsai.core import parent

        r = object.__new__(Repl)
        # Exactly the state after a spawn: the bar populated the cache
        # a moment ago, before the child existed.
        r._agents_count = (_t.monotonic(), 0)
        r._count_agents = lambda: 1
        self.assertEqual(parent.agents_running(r), 0, "precondition")
        self.assertEqual(
            r._count_agents(), 1, "the honest count must not be cached"
        )

    def test_the_first_iteration_runs_before_any_wait(self):
        """If it waited first the stale window would close on its own, and this
        would be a latency bug rather than a correctness one."""
        body = inspect.getsource(
            __import__("yvsai.app", fromlist=["Repl"]).Repl.watch_agents
        )
        i = body.index("def loop()")
        rest = body[i:]
        self.assertLess(
            rest.index("_count_agents()"),
            rest.index("stop.wait("),
            "the check happens first, so a stale zero ends the thread",
        )


if __name__ == "__main__":
    unittest.main()
