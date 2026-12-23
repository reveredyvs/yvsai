"""The poll lock: one process at a time long-polls a bot token."""

from __future__ import annotations

import fcntl
import os

from yvsai import paths


class PollLock:
    """One poller across processes."""

    def __init__(self, path=None):
        self.path = path or paths.telegram_lock_file()
        self._fd: int | None = None

    def acquire(self) -> bool:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(self.path, os.O_CREAT | os.O_RDWR | os.O_CLOEXEC, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            os.close(fd)
            return False
        self._fd = fd
        # Record who holds it, so a second instance can name the
        # process to quit rather than just "another one".
        try:
            os.ftruncate(fd, 0)
            os.write(fd, str(os.getpid()).encode())
        except OSError:  # pragma: no cover
            pass
        return True

    def holder_pid(self) -> int:
        """The pid the current holder wrote, or 0."""
        try:
            return int(self.path.read_text().strip() or "0")
        except (OSError, ValueError):
            return 0

    def release(self) -> None:
        fd = self._fd
        self._fd = None
        if fd is not None:
            try:
                fcntl.flock(fd, fcntl.LOCK_UN)
            finally:
                os.close(fd)

    def held(self) -> bool:
        return self._fd is not None
