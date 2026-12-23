"""A thread that lives as long as the process and does every launch."""

from __future__ import annotations

import os
import queue
import signal
import subprocess
import threading


class Launcher:
    def __init__(self, name: str = "launcher", who: str = ""):
        # `name` is the thread's; `who` is what a refusal calls it.
        self.name = name
        self.who = who or f"the {name}"
        self._lock = threading.Lock()
        self._jobs: queue.Queue = queue.Queue()
        self._thread = None

    def run(self, fn, wall: float):
        """`fn()` on the launcher's thread, its value or its exception here;
        `TimeoutError` past `wall`, and the launch is then ended by the
        launcher when it lands."""
        with self._lock:
            if self._thread is None:
                self._thread = threading.Thread(
                    target=self._serve, name=self.name, daemon=True
                )
                self._thread.start()
        job = {"fn": fn, "done": threading.Event(), "abandoned": False}
        self._jobs.put(job)
        if not job["done"].wait(wall):
            with self._lock:
                if not job["done"].is_set():
                    job["abandoned"] = True
                    raise TimeoutError(f"{self.who} did not answer")
        if "error" in job:
            raise job["error"]
        return job["value"]

    def _serve(self) -> None:
        while True:
            job = self._jobs.get()
            try:
                value, error = job["fn"](), None
            except BaseException as e:  # noqa: BLE001
                value, error = None, e
            with self._lock:
                if job["abandoned"]:
                    discard(value)
                elif error is not None:
                    job["error"] = error
                else:
                    job["value"] = value
                job["done"].set()


def discard(value) -> None:
    if isinstance(value, subprocess.Popen):
        if value.poll() is None:
            kill_group(value)
        try:
            value.wait(timeout=5)
        except subprocess.TimeoutExpired:
            pass


def kill_group(p: subprocess.Popen) -> None:
    """SIGKILL the launched process's group."""
    try:
        os.killpg(p.pid, signal.SIGKILL)
    except OSError:
        pass
