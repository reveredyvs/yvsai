"""A wait on the turn's thread that runs long says so in the trace."""

from __future__ import annotations

import inspect
import time
import unittest

from yvsai.core import trace


class _Spy:
    def __init__(self, case):
        self.rows = []
        real = trace.event

        def spy(kind, **f):
            self.rows.append((kind, f))

        trace.event = spy
        case.addCleanup(setattr, trace, "event", real)

    def slow(self):
        return [f for k, f in self.rows if k == "slow"]


class TheRow(unittest.TestCase):
    def setUp(self):
        old = trace.SLOW_S
        trace.SLOW_S = 0.05
        self.addCleanup(setattr, trace, "SLOW_S", old)
        self.spy = _Spy(self)

    def test_a_wait_past_the_floor_is_one_row_naming_it(self):
        with trace.slow("goal measure"):
            time.sleep(0.08)
        (row,) = self.spy.slow()
        self.assertEqual(row["what"], "goal measure")
        self.assertGreaterEqual(row["secs"], 0.05)

    def test_a_quick_one_writes_nothing(self):
        with trace.slow("goal measure"):
            pass
        self.assertEqual(self.spy.slow(), [])

    def test_a_wait_that_raises_is_still_said(self):
        with self.assertRaises(ValueError):
            with trace.slow("plugin check"):
                time.sleep(0.08)
                raise ValueError("x")
        self.assertEqual(len(self.spy.slow()), 1)

    def test_the_decorated_form_returns_what_it_wrapped(self):
        @trace.timed("todo measure")
        def measure(x):
            time.sleep(0.08)
            return x * 2

        self.assertEqual(measure(21), 42)
        self.assertEqual(self.spy.slow()[0]["what"], "todo measure")


class EveryWaitIsWrapped(unittest.TestCase):
    """Each wait named above carries the wrapper."""

    def _named(self, fn) -> str:
        return getattr(inspect.unwrap(fn), "__name__", "") and getattr(
            fn, "__slow__", ""
        )

    def test_the_round_boundary_and_the_turns_start(self):
        from yvsai.app import Repl
        from yvsai.backend.embedder import Embedder
        from yvsai.core import livereload
        from yvsai.core.session import Session

        for fn, what in (
            (Session._work_mismatch, "goal measure"),
            (Session._todo_mismatch, "todo measure"),
            (Session._work_recall, "recall by meaning"),
            (Session._answered_before, "already answered"),
            (Session._plugin_batch, "PostToolBatch hooks"),
            (Session._lsp_after, "language server"),
            (Repl._plugins_wait, "plugin check"),
            (livereload.check, "live reload"),
            (Embedder._start_locked, "embedder start"),
        ):
            with self.subTest(what=what):
                self.assertEqual(self._named(fn), what)


if __name__ == "__main__":
    unittest.main()
