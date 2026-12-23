"""Esc, while something is running."""

from __future__ import annotations

import sys
import threading
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.core.harness import call_outcome
from yvsai.tools.builtin import Command, run_interruptible  # noqa: E402


class AnythingLongRunningCanBeStopped(unittest.TestCase):
    def setUp(self):
        Command._running = None
        self.addCleanup(setattr, Command, "_running", None)

    def _in_background(self, fn):
        box = {}

        def go():
            t0 = time.time()
            box["result"] = fn()
            box["elapsed"] = time.time() - t0

        th = threading.Thread(target=go)
        th.start()
        return box, th

    def test_the_child_is_registered_while_it_runs(self):
        """abort_running() can only stop what it can see."""
        box, th = self._in_background(
            lambda: run_interruptible(["sleep", "5"], timeout=30)
        )
        time.sleep(0.6)
        self.assertIsNotNone(Command._running)
        Command.abort_running()
        th.join(timeout=10)

    def test_aborting_returns_promptly(self):
        box, th = self._in_background(
            lambda: run_interruptible(["sleep", "30"], timeout=60)
        )
        time.sleep(0.6)
        Command.abort_running()
        th.join(timeout=10)
        self.assertFalse(th.is_alive())
        self.assertLess(box["elapsed"], 5, "it waited for the process instead")

    def test_it_is_deregistered_afterwards(self):
        run_interruptible(["true"], timeout=10)
        self.assertIsNone(Command._running)

    def test_output_and_exit_code_survive(self):
        r = run_interruptible(["echo", "hello"], timeout=10)
        self.assertEqual(r.returncode, 0)
        self.assertIn("hello", r.stdout)

    def test_a_failing_command_reports_its_code(self):
        r = run_interruptible(["false"], timeout=10)
        self.assertNotEqual(r.returncode, 0)

    def test_a_timeout_still_raises(self):
        import subprocess

        with self.assertRaises(subprocess.TimeoutExpired):
            run_interruptible(["sleep", "10"], timeout=1)

    def test_a_timed_out_command_is_actually_stopped(self):
        """communicate(timeout=) raises and leaves the child running."""
        import subprocess

        proc_seen = {}
        real = subprocess.Popen

        def spy(*a, **k):
            p = real(*a, **k)
            proc_seen["p"] = p
            return p

        subprocess.Popen = spy
        self.addCleanup(setattr, subprocess, "Popen", real)
        with self.assertRaises(subprocess.TimeoutExpired):
            run_interruptible(["sleep", "10"], timeout=1)
        p = proc_seen["p"]
        for _ in range(50):
            if p.poll() is not None:
                break
            time.sleep(0.1)
        self.assertIsNotNone(p.poll(), "the child outlived its own timeout")

    def test_a_timeout_deregisters_the_child(self):
        import subprocess

        with self.assertRaises(subprocess.TimeoutExpired):
            run_interruptible(["sleep", "10"], timeout=1)
        self.assertIsNone(Command._running)

    def test_the_typed_shell_path_uses_it(self):
        """The bug was that !cmd had its own subprocess.run."""
        src = (
            Path(__file__).resolve().parents[1] / "src" / "yvsai" / "app.py"
        ).read_text() + (
            Path(__file__).resolve().parents[1]
            / "src"
            / "yvsai"
            / "core"
            / "session.py"
        ).read_text()
        i = src.index("def shell(")
        body = src[i : i + 2000]
        self.assertIn("run_interruptible", body)
        self.assertNotIn("subprocess.run(", body)


class BusyMustSurviveACompaction(unittest.TestCase):
    """set_busy(False) at the end of an automatic compaction cleared the turn's
    own busy flag, and Esc is gated on it."""

    def test_auto_compaction_does_not_clear_busy(self):
        src = (
            Path(__file__).resolve().parents[1] / "src" / "yvsai" / "app.py"
        ).read_text() + (
            Path(__file__).resolve().parents[1]
            / "src"
            / "yvsai"
            / "core"
            / "session.py"
        ).read_text()
        i = src.index("def do_compact(")
        body = src[i : src.index("def ", i + 10)]
        self.assertNotIn("set_busy(False)", body)


if __name__ == "__main__":
    unittest.main()


class EscStopsTheTurnAndNotJustTheProcess(unittest.TestCase):
    """Esc killed the child and the turn carried on regardless."""

    def _kind(self, **kw):
        kw.setdefault("finish", "stop")
        kw.setdefault("tool", "bash")
        kw.setdefault("args", {"command": "sleep 30"})
        kw.setdefault("repeats", 0)
        return call_outcome(
            kw["finish"],
            kw["tool"],
            kw["args"],
            kw["repeats"],
            stopped=kw.get("stopped", False),
        )

    def test_a_stopped_call_does_not_run(self):
        kind, _, _ = self._kind(stopped=True)
        self.assertEqual(kind, "stop")

    def test_stopping_beats_every_other_verdict(self):
        # Truncated AND repeated AND stopped: the user pressed Esc, and
        # that is the only one of the three they will be looking for on
        # screen.
        kind, _, _ = self._kind(
            stopped=True, finish="length", args={}, repeats=3
        )
        self.assertEqual(kind, "stop")

    def test_a_stop_is_not_counted_as_an_attempt(self):
        # Same reasoning as a truncation: it is a non-event, and
        # counting it leaves the next real call one step from the
        # repeat guard.
        _, _, counts = self._kind(stopped=True)
        self.assertFalse(counts)

    def test_it_says_who_stopped_it(self):
        _, said, _ = self._kind(stopped=True)
        self.assertIn("stopped", said.lower())
        self.assertIn("user", said.lower())

    def test_it_does_not_read_as_a_tool_failure(self):
        _, said, _ = self._kind(stopped=True)
        self.assertNotIn("error", said.lower())
        self.assertNotIn("-15", said)

    def test_without_a_stop_the_old_precedence_is_untouched(self):
        self.assertEqual(self._kind()[0], "run")
        self.assertEqual(self._kind(repeats=2)[0], "repeat")
        self.assertEqual(self._kind(finish="length", args={})[0], "cut")


class TheRoundStopsWhenTheUserDoes(unittest.TestCase):
    def _tool_loop(self) -> str:
        src = (
            Path(__file__).resolve().parents[1] / "src" / "yvsai" / "app.py"
        ).read_text() + (
            Path(__file__).resolve().parents[1]
            / "src"
            / "yvsai"
            / "core"
            / "session.py"
        ).read_text()
        i = src.index("        while calls and not self._interrupt.is_set()")
        return src[i : src.index("\n    # ----", i)]

    def test_the_remaining_calls_of_a_round_are_not_dispatched(self):
        body = self._tool_loop()
        i = body.index("for call in calls:")
        j = body.index('if kind == "stop":', i)
        self.assertIn("_interrupt.is_set()", body[i:j])

    def test_the_trace_agrees_with_the_screen(self):
        body = self._tool_loop()
        i = body.index('"tool_result",')
        self.assertIn("ok=succeeded", body[i : i + 200])

    def test_no_fresh_request_goes_out_after_a_stop(self):
        # 11:59:43 interrupt, 11:59:43 turn_start. This is the one you
        # see. The first _turn() in this slice is the end-of-round one,
        # inside the while body.
        body = self._tool_loop()
        head = body[: body.index("self._turn(")]
        j = head.rindex("\n            for retry in (False, True):")
        # The guard reads the flag and leaves the round.
        k = head.rindex("_interrupt.is_set()", 0, j)
        self.assertIn("break", head[k:j])
        self.assertNotIn("self._turn(", head[k:j])
        self.assertNotIn("stream_chat", head[k:j])

    def test_a_queued_message_is_not_delivered_after_a_stop(self):
        """What sits between the guard and the request now."""
        import inspect

        from yvsai.app import Repl

        src = inspect.getsource(Repl._take_queued)
        self.assertIn("_interrupt.is_set()", src)
