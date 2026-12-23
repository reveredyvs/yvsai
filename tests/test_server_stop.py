from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.backend.server import ServerManager  # noqa: E402


class _FakeProc:
    def __init__(self, alive=True):
        self._alive = alive
        self.terminated = False

    def poll(self):
        return None if self._alive else 0

    def terminate(self):
        self.terminated = True
        self._alive = False

    def wait(self, timeout=None):
        return 0

    def kill(self):
        self._alive = False


class StopOnlyWaitsForVramItCanFree(unittest.TestCase):
    def setUp(self):
        self.srv = ServerManager()
        self.waited = []
        self.srv._wait_vram_free = lambda *a, **k: self.waited.append(True)

    def test_an_adopted_server_is_not_ours_to_stop(self):
        """adopt_running sets running=True but leaves proc None: we never had a
        handle."""
        self.srv.proc = None
        self.srv.state.running = True
        self.assertFalse(self.srv.stop())
        self.assertEqual(
            self.waited, [], "must not wait for VRAM it cannot free"
        )

    def test_nothing_running_waits_for_nothing(self):
        self.assertFalse(self.srv.stop())
        self.assertEqual(self.waited, [])

    def test_a_server_we_started_is_stopped_and_waited_for(self):
        proc = _FakeProc()
        self.srv.proc = proc
        self.srv.state.running = True
        self.assertTrue(self.srv.stop())
        self.assertTrue(proc.terminated)
        self.assertEqual(self.waited, [True])

    def test_an_already_dead_child_is_not_waited_for(self):
        self.srv.proc = _FakeProc(alive=False)
        self.assertFalse(self.srv.stop())
        self.assertEqual(self.waited, [])

    def test_state_is_cleared_either_way(self):
        self.srv.proc = None
        self.srv.state.running = True
        self.srv.state.pid = 1234
        self.srv.stop()
        self.assertFalse(self.srv.state.running)
        self.assertIsNone(self.srv.state.pid)

    def test_wait_can_still_be_declined(self):
        self.srv.proc = _FakeProc()
        self.assertTrue(self.srv.stop(wait_vram=False))
        self.assertEqual(self.waited, [])


if __name__ == "__main__":
    unittest.main()


class WhatItSaysAfterwards(unittest.TestCase):
    """ "server stopped" was printed unconditionally, including when nothing had
    been stopped."""

    def _msg(self, stopped, still_up):
        from yvsai.backend.server import stop_message

        return stop_message(stopped, still_up)

    def test_it_only_claims_a_stop_when_there_was_one(self):
        self.assertIn("stopped", self._msg(True, False))

    def test_an_adopted_server_is_reported_as_still_running(self):
        m = self._msg(False, True)
        self.assertIn("still running", m)
        self.assertNotIn("VRAM released", m)

    def test_it_points_at_the_way_out(self):
        self.assertIn("/server kill", self._msg(False, True))

    def test_nothing_running_says_nothing_happened(self):
        self.assertIn("no local server", self._msg(False, False))
