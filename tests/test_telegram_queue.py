"""The daemon's inbound queue (`core/telegram/queue.py`)."""

import json
import os
import signal
import stat
import subprocess
import sys
import tempfile
import textwrap
import unittest
from unittest import mock

from yvsai import paths
from yvsai.core.telegram import queue


def _update(uid: int, text: str = "hi") -> dict:
    return {
        "update_id": uid,
        "message": {"message_id": uid, "chat": {"id": 1}, "text": text},
    }


class _Home(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.home = self._tmp.name
        p = mock.patch.dict(os.environ, {"YVSAI_HOME": self.home})
        p.start()
        self.addCleanup(p.stop)
        self.addCleanup(self._tmp.cleanup)


class PutBeforeAcknowledge(_Home):
    def test_a_killed_process_leaves_its_entry(self):
        # A real process puts an update and is killed before it is
        # handled: the entry, and the offset past it, are on disk.
        code = textwrap.dedent(
            """
            import os, signal
            from yvsai.core.telegram import queue
            queue.put({"update_id": 41, "message": {"text": "later"}})
            os.kill(os.getpid(), signal.SIGKILL)
            """
        )
        sealed = tempfile.mkdtemp()
        self.addCleanup(lambda: __import__("shutil").rmtree(sealed, True))
        env = {**os.environ, "YVSAI_HOME": self.home, "HOME": sealed}
        done = subprocess.run(
            [sys.executable, "-c", code], env=env, timeout=60, check=False
        )
        self.assertEqual(done.returncode, -signal.SIGKILL)
        self.assertEqual(
            queue.pending(),
            [{"update_id": 41, "message": {"text": "later"}}],
        )
        self.assertEqual(queue.next_offset(), 42)

    def test_the_offset_is_past_the_highest_id_ever_put(self):
        self.assertEqual(queue.next_offset(), 0)
        queue.put(_update(7))
        self.assertEqual(queue.next_offset(), 8)
        queue.put(_update(3))
        self.assertEqual(queue.next_offset(), 8)
        queue.done(7)
        self.assertEqual(queue.next_offset(), 8)

    def test_an_entry_is_private(self):
        queue.put(_update(5))
        entry = paths.telegram_queue_dir() / "5.json"
        self.assertEqual(stat.S_IMODE(os.stat(entry).st_mode), 0o600)


class ADuplicateIsOne(_Home):
    def test_the_same_update_twice(self):
        queue.put(_update(9))
        queue.put(_update(9, text="again"))
        self.assertEqual(queue.pending(), [_update(9)])

    def test_a_handled_update_delivered_again_is_not_handled_again(self):
        queue.put(_update(12))
        queue.done(12)
        queue.put(_update(12))
        self.assertEqual(queue.pending(), [])


class InOrder(_Home):
    def test_pending_is_by_update_id(self):
        # By number, never by file name: "100.json" sorts before
        # "9.json".
        for uid in (9, 10, 100):
            queue.put(_update(uid))
        self.assertEqual(
            [u["update_id"] for u in queue.pending()], [9, 10, 100]
        )

    def test_an_id_below_the_offset_is_not_written(self):
        queue.put(_update(10))
        queue.put(_update(9))
        self.assertEqual([u["update_id"] for u in queue.pending()], [10])

    def test_done_takes_it_away(self):
        queue.put(_update(1))
        queue.done(1)
        queue.done(1)
        self.assertEqual(queue.pending(), [])


class WhereItWasHandedIsKept(_Home):
    def test_a_routed_entry_says_where_it_went(self):
        queue.put(_update(40))
        self.assertIsNone(queue.routed(40))
        where = {"uuid": "u1", "thread": 500, "msg": {"text": "hi"}}
        queue.route(40, where)
        self.assertEqual(queue.routed(40), where)
        self.assertEqual(queue.pending(), [_update(40)])

    def test_routing_an_entry_already_taken_writes_nothing(self):
        queue.put(_update(41))
        queue.done(41)
        queue.route(41, {"uuid": "u1"})
        self.assertIsNone(queue.routed(41))
        self.assertEqual(queue.pending(), [])


class ThirdFailureMoves(_Home):
    def test_the_entry_leaves_pending_for_failed(self):
        queue.put(_update(20))
        self.assertFalse(queue.failed(20, "first"))
        self.assertFalse(queue.failed(20, "second"))
        self.assertEqual(len(queue.pending()), 1)
        self.assertTrue(queue.failed(20, "third"))
        self.assertEqual(queue.pending(), [])
        moved = paths.telegram_queue_dir() / "failed" / "20.json"
        kept = json.loads(moved.read_text())
        self.assertEqual(kept["update"], _update(20))
        self.assertEqual(kept["why"], ["first", "second", "third"])
        self.assertEqual(queue.failed_ids(), [20])

    def test_an_entry_that_does_not_read_is_set_aside(self):
        d = paths.telegram_queue_dir()
        d.mkdir(parents=True)
        (d / "30.json").write_text("{not json")
        queue.put(_update(31))
        self.assertEqual(queue.pending(), [_update(31)])
        self.assertEqual(queue.failed_ids(), [30])

    def test_a_link_is_not_read(self):
        d = paths.telegram_queue_dir()
        d.mkdir(parents=True)
        elsewhere = os.path.join(self.home, "planted.json")
        with open(elsewhere, "w") as f:
            json.dump({"update": _update(40), "failures": 0, "why": []}, f)
        os.symlink(elsewhere, d / "40.json")
        self.assertEqual(queue.pending(), [])


if __name__ == "__main__":
    unittest.main()
