"""The launcher: one thread that lives as long as the process and does every
launch whose child must die with the PROCESS.
"""

from __future__ import annotations

import os
import subprocess
import sys
import textwrap
import threading
import time
import unittest
from pathlib import Path

from yvsai.backend import embedder as E
from yvsai.core import launcher

SRC = str(Path(__file__).resolve().parent.parent / "src")


def _armed_sleep() -> subprocess.Popen:
    return subprocess.Popen(
        ["sleep", "60"],
        stdin=subprocess.DEVNULL,
        start_new_session=True,
        preexec_fn=E._die_with_parent,
    )


def _gone(pid: int, wait: float = 3.0) -> bool:
    deadline = time.monotonic() + wait
    while time.monotonic() < deadline:
        try:
            with open(f"/proc/{pid}/stat") as f:
                if f.read().rsplit(")", 1)[1].split()[0] == "Z":
                    return True
        except OSError:
            return True
        time.sleep(0.05)
    return False


def _on_a_thread_that_ends(fn):
    box = {}

    def go():
        box["value"] = fn()

    th = threading.Thread(target=go)
    th.start()
    th.join()
    return box["value"]


class AChildOutlivesTheThreadThatAskedForIt(unittest.TestCase):
    def _reap(self, p):
        def end():
            if p.poll() is None:
                p.kill()
            p.wait()

        self.addCleanup(end)

    def test_the_mechanism_a_child_forked_on_an_ending_thread_dies(self):
        # The control that says the test below is about something: the
        # same launch made on the ending thread itself is killed.
        p = _on_a_thread_that_ends(_armed_sleep)
        self._reap(p)
        self.assertTrue(_gone(p.pid), "the probe child should have died")
        self.assertEqual(p.wait(timeout=3), -9)

    def test_launched_through_the_launcher_it_lives_on(self):
        lnch = launcher.Launcher("test-launcher")
        p = _on_a_thread_that_ends(lambda: lnch.run(_armed_sleep, 5))
        self._reap(p)
        time.sleep(0.5)
        self.assertIsNone(p.poll(), "the child died with the asking thread")

    def test_and_it_still_dies_with_the_process(self):
        # The other half of the contract: the signal is still armed,
        # and now it is the PROCESS ending that fires it.
        script = textwrap.dedent(
            f"""
            import sys, threading
            sys.path.insert(0, {SRC!r})
            from yvsai.core import launcher
            from tests.test_launcher import _armed_sleep, _on_a_thread_that_ends
            lnch = launcher.Launcher("t")
            p = _on_a_thread_that_ends(lambda: lnch.run(_armed_sleep, 5))
            print(p.pid, flush=True)
            import os
            os._exit(0)
            """
        )
        out = subprocess.run(
            [sys.executable, "-c", script],
            capture_output=True,
            text=True,
            timeout=30,
            cwd=str(Path(SRC).parent),
            env={**os.environ, "PYTHONPATH": str(Path(SRC).parent)},
        )
        self.assertEqual(out.returncode, 0, out.stderr)
        pid = int(out.stdout.split()[0])
        if not _gone(pid):
            os.kill(pid, 9)
            self.fail("the child outlived the process that launched it")

    def test_an_abandoned_launch_is_ended_not_leaked(self):
        lnch = launcher.Launcher("test-launcher")
        made = []

        def slow():
            time.sleep(0.3)
            p = subprocess.Popen(
                ["sleep", "60"],
                stdin=subprocess.DEVNULL,
                start_new_session=True,
            )
            made.append(p)
            return p

        with self.assertRaises(TimeoutError):
            lnch.run(slow, 0.05)
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            if made and made[0].returncode is not None:
                break
            time.sleep(0.05)
        self.assertTrue(made, "the launch never ran")
        self.assertEqual(made[0].returncode, -9)


class TheScreenUsesTheSameLauncher(unittest.TestCase):
    def test_the_private_screen_launches_through_it(self):
        from yvsai.core.screen import private

        self.assertIsInstance(private._launcher, launcher.Launcher)


if __name__ == "__main__":
    unittest.main()
