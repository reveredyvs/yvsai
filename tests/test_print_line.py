"""A `-p` run is told it is one: nobody at the keyboard, every card answered as
nobody asked, and its last message printed as the answer.
"""

from __future__ import annotations

import sys
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))


class ThePrintRunIsSaid(unittest.TestCase):
    def _env(self, printing: bool) -> str:
        import yvsai.app as app_mod

        class Stub:
            _started_at = time.time()
            _used_models = staticmethod(lambda: [])
            settings: dict = {}
            _print_run = printing
            _env_block = app_mod.Repl._env_block

        return Stub()._env_block()

    def test_a_print_run_is_told(self):
        env = " ".join(self._env(True).split())
        self.assertIn("one prompt from the shell", env)
        self.assertIn("nobody is at the keyboard", env)
        self.assertIn("printed as the answer", env)

    def test_a_terminal_is_told_nothing_of_it(self):
        self.assertNotIn("one prompt from the shell", self._env(False))


if __name__ == "__main__":
    unittest.main()
