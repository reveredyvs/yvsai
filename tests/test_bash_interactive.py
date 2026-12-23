"""A command that wants input, and a command you decide to stop waiting for."""

from __future__ import annotations

import sys
import threading
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.tools.builtin import Command, run_or_detach  # noqa: E402


class NothingCanWaitOnAKeystroke(unittest.TestCase):
    def setUp(self):
        Command._running = None
        Command.reset_detach()
        self.addCleanup(setattr, Command, "_running", None)

    def test_a_script_that_reads_stdin_ends_at_once(self):
        t0 = time.time()
        out, code, job = run_or_detach(
            "python3 -c \"input('choice: ')\"", timeout=10
        )
        self.assertLess(time.time() - t0, 5, "it waited for input")
        self.assertIsNone(job, "it should not have been adopted")
        self.assertNotEqual(code, 0)

    def test_and_says_why(self):
        out, _, _ = run_or_detach(
            "python3 -c \"input('choice: ')\"", timeout=10
        )
        self.assertIn("EOF", out)

    def test_a_command_that_wants_no_input_is_unaffected(self):
        out, code, job = run_or_detach("echo hello", timeout=10)
        self.assertEqual(code, 0)
        self.assertIsNone(job)
        self.assertIn("hello", out)

    def test_piped_input_still_arrives(self):
        # /dev/null is the *default* stdin, not an override
        out, code, _ = run_or_detach(
            "printf 'zed\\n' | python3 -c \"print(input())\"", timeout=10
        )
        self.assertEqual(code, 0)
        self.assertIn("zed", out)


class YouCanStopWaitingWithoutKillingIt(unittest.TestCase):
    def setUp(self):
        Command._running = None
        Command.reset_detach()
        self.addCleanup(setattr, Command, "_running", None)

    def test_ctrl_b_hands_it_to_the_job_list(self):
        box = {}

        def go():
            box["r"] = run_or_detach("sleep 20", timeout=120)

        th = threading.Thread(target=go)
        th.start()
        time.sleep(0.5)
        Command.request_background()
        th.join(timeout=10)
        out, code, job = box["r"]
        self.assertIsNotNone(job, "it should have been adopted")
        self.assertIsNone(code, "it is still running, so there is no exit yet")
        from yvsai.tools import jobs as jobs_mod

        jobs_mod.kill(job.id)

    def test_it_returns_promptly_rather_than_at_the_timeout(self):
        t0 = time.time()
        th = threading.Thread(
            target=lambda: run_or_detach("sleep 20", timeout=120)
        )
        th.start()
        time.sleep(0.3)
        Command.request_background()
        th.join(timeout=10)
        self.assertLess(time.time() - t0, 6)
        from yvsai.tools import jobs as jobs_mod

        jobs_mod.kill_all()

    def test_the_request_does_not_leak_into_the_next_command(self):
        # One press, one command. A latched flag would send everything
        # afterwards straight to the job list.
        Command.request_background()
        Command.reset_detach()
        out, code, job = run_or_detach("echo hi", timeout=10)
        self.assertIsNone(job)
        self.assertEqual(code, 0)


class ProgressIsVisibleBeforeItFinishes(unittest.TestCase):
    def setUp(self):
        Command._running = None
        Command.reset_detach()
        self.addCleanup(setattr, Command, "_running", None)

    def test_output_is_reported_while_it_runs(self):
        seen: list[str] = []
        run_or_detach(
            "echo first; sleep 1.2; echo second",
            timeout=20,
            on_progress=seen.append,
        )
        self.assertTrue(seen, "nothing was reported before it finished")
        self.assertTrue(
            any("first" in s for s in seen),
            f"the first line never surfaced: {seen}",
        )


if __name__ == "__main__":
    unittest.main()
