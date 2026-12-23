"""A `-p` run's rows prune among themselves."""

from __future__ import annotations

import tempfile
import time
import unittest
from pathlib import Path

from yvsai.store.db import Database


class ThePrintRunsPruneApart(unittest.TestCase):
    def setUp(self):
        self.d = Database(Path(tempfile.mkdtemp()) / "yvsai.db")

    def make(self, printed: bool, n: int) -> list[int]:
        ids = []
        for _ in range(n):
            ids.append(
                self.d.new_session("", {"print": True} if printed else {})
            )
            time.sleep(0.002)
        return ids

    def left(self) -> set[int]:
        return {
            r["id"] for r in self.d._conn().execute("SELECT id FROM sessions")
        }

    def test_print_runs_do_not_push_conversations_out(self):
        mine = self.make(False, 3)
        self.make(True, 5)
        self.d.prune(3, keep_print=2)
        self.assertTrue(set(mine) <= self.left())

    def test_the_print_runs_keep_their_newest(self):
        self.make(False, 1)
        runs = self.make(True, 5)
        self.d.prune(3, keep_print=2)
        self.assertEqual(self.left() & set(runs), set(runs[-2:]))

    def test_the_control_conversations_still_prune(self):
        mine = self.make(False, 5)
        self.d.prune(3, keep_print=2)
        self.assertEqual(self.left(), set(mine[-3:]))


if __name__ == "__main__":
    unittest.main()
