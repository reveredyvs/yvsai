"""A view or a switch runs while the model is working; the rest waits."""

from __future__ import annotations

import sys
import time
import unittest
from pathlib import Path
from types import SimpleNamespace as NS

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai import app as A  # noqa: E402
from yvsai import commands  # noqa: E402
from yvsai.ui import theme  # noqa: E402
from yvsai.ui.screen import Transcript  # noqa: E402

commands.load()


class _Stub:
    def __init__(self, busy=True):
        self.calls: list[str] = []
        self._last_activity = 0.0
        self._tg_inbox: list[str] = []
        self._queued: list[str] = []
        self._worker = NS(is_alive=lambda: busy)
        self.t = theme.get("fool")
        self.timestamps = False
        self.transcript = Transcript()
        self.screen = None

    def cmd(self, line):
        self.calls.append(line)
        return True

    def _record_command(self, *a, **k):
        pass

    _echoes = staticmethod(A.Repl._echoes)
    _run_live = A.Repl._run_live
    _run_command = A.Repl._run_command


class LiveCommands(unittest.TestCase):
    def setUp(self):
        from yvsai.ui import render

        self.addCleanup(render.set_sink, render._sink)
        render.set_sink(Transcript())

    def wait(self, stub, n=1):
        for _ in range(100):
            if len(stub.calls) >= n:
                return
            time.sleep(0.02)

    def test_a_view_runs_while_the_turn_is_busy(self):
        stub = _Stub(busy=True)
        A.Repl._submit(stub, "/help")
        self.wait(stub)
        self.assertEqual(stub.calls, ["/help"])
        self.assertEqual(stub._queued, [])

    def test_a_switch_runs_while_the_turn_is_busy(self):
        stub = _Stub(busy=True)
        A.Repl._submit(stub, "/yolo off")
        self.wait(stub)
        self.assertEqual(stub.calls, ["/yolo off"])

    def test_a_conversation_edit_still_queues(self):
        stub = _Stub(busy=True)
        A.Repl._submit(stub, "/new")
        time.sleep(0.1)
        self.assertEqual(stub.calls, [])
        self.assertEqual(stub._queued, ["/new"])

    def test_plain_text_still_queues(self):
        stub = _Stub(busy=True)
        A.Repl._submit(stub, "hello there")
        self.assertEqual(stub._queued, ["hello there"])


class TheEcho(unittest.TestCase):
    def test_a_view_leaves_no_card(self):
        self.assertFalse(A.Repl._echoes("/params"))
        self.assertFalse(A.Repl._echoes("/perms"))

    def test_an_action_and_a_message_do(self):
        self.assertTrue(A.Repl._echoes("/new"))
        self.assertTrue(A.Repl._echoes("hello"))

    def test_a_switch_does_not_its_row_is_the_record(self):
        self.assertFalse(A.Repl._echoes("/yolo on"))
        self.assertFalse(A.Repl._echoes("/set hooks off"))


if __name__ == "__main__":
    unittest.main()
