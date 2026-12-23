"""Loading a local model means you are on the local model."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))


class _Fake:
    """Only the parts of a Repl `load()` touches."""

    def __init__(self):
        from yvsai.backend.providers import Provider

        self.remote = Provider(
            name="openrouter",
            base_url="https://openrouter.ai/api/v1",
            model="deepseek/deepseek-v4-flash",
            context=1_000_000,
        )
        self.deactivated = False


class LoadingLocalLeavesTheEndpoint(unittest.TestCase):
    def setUp(self):
        import os

        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.prev = os.environ.get("YVSAI_HOME")
        os.environ["YVSAI_HOME"] = self.tmp.name

        def restore():
            if self.prev is None:
                os.environ.pop("YVSAI_HOME", None)
            else:
                os.environ["YVSAI_HOME"] = self.prev

        self.addCleanup(restore)

    def repl(self):
        from yvsai.app import Repl

        r = object.__new__(Repl)
        r.remote = _Fake().remote
        return r

    def test_going_local_clears_the_endpoint(self):
        r = self.repl()
        r.go_local()
        self.assertIsNone(r.remote)

    def test_it_does_not_come_back_next_boot(self):
        # The same bug one restart later: `active` is what the banner
        # reads
        from yvsai.backend import providers as prov

        r = self.repl()
        r.go_local()
        self.assertIsNone(prov.providers.active)

    def test_it_is_quiet_when_there_was_no_endpoint(self):
        r = self.repl()
        r.remote = None
        self.assertIs(r.go_local(), False)

    def test_it_says_so_when_there_was_one(self):
        self.assertIs(self.repl().go_local(), True)


class TheWindowFollowsTheModel(unittest.TestCase):
    def test_a_hosted_window_does_not_outlive_the_switch(self):
        from yvsai.app import Repl

        r = object.__new__(Repl)
        r.remote = _Fake().remote
        self.assertEqual(r.remote.window(), 1_000_000)
        r.go_local()
        self.assertIsNone(r.remote)
