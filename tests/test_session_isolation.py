"""Turns are isolated per session in the trace."""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.core import trace  # noqa: E402


class SessionIsolation(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        prev = os.environ.get("YVSAI_HOME")
        os.environ["YVSAI_HOME"] = self.tmp.name
        self.addCleanup(
            lambda: (
                os.environ.__setitem__("YVSAI_HOME", prev)
                if prev
                else os.environ.pop("YVSAI_HOME", None)
            )
        )
        import importlib

        from yvsai import paths

        importlib.reload(paths)
        self.addCleanup(lambda: importlib.reload(paths))
        # Reload trace too: it caches paths at import, and a prior
        # test's YVSAI_HOME would otherwise leave it pointing at the
        # wrong dir.
        importlib.reload(trace)
        self.addCleanup(lambda: importlib.reload(trace))

    def test_setting_session_id_stamps_the_trace(self):
        """Setting the Repl's _session_id must propagate to the trace so every
        event carries which conversation it belongs to."""
        from yvsai.app import Repl
        from yvsai.core import trace

        repl = Repl()
        repl._session_id = 250
        self.assertEqual(trace.tracer.session, "250")

    def test_events_carry_the_session(self):
        from yvsai.app import Repl
        from yvsai.core import trace

        repl = Repl()
        repl._session_id = 250
        trace.event("turn_start", label="thinking")
        # Read the last event from the trace file
        path = trace.tracer.path()
        lines = path.read_text().strip().splitlines()
        last = lines[-1]
        self.assertIn('"s": "250"', last)


if __name__ == "__main__":
    unittest.main()
