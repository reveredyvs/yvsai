"""The session picker switches the shared Repl's session and re-stamps the
trace.
"""

import os
import sys
import tempfile
import unittest
from pathlib import Path


def _restore_home(prev) -> None:
    import os

    if prev is None:
        os.environ.pop("YVSAI_HOME", None)
    else:
        os.environ["YVSAI_HOME"] = prev


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))


class SessionPicker(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        prev = os.environ.get("YVSAI_HOME")
        os.environ["YVSAI_HOME"] = self.tmp.name
        self.addCleanup(lambda: _restore_home(prev))
        import importlib

        from yvsai import paths

        importlib.reload(paths)
        self.addCleanup(lambda: importlib.reload(paths))

    def test_switching_session_re_stamps_the_trace(self):
        from yvsai.app import Repl
        from yvsai.core import trace

        repl = Repl()
        repl._session_id = 250
        self.assertEqual(trace.tracer.session, "250")
        repl._session_id = 2
        self.assertEqual(trace.tracer.session, "2")


if __name__ == "__main__":
    unittest.main()
