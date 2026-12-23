"""Who holds a port, and where the next free one is."""

from __future__ import annotations

import os
import socket
from dataclasses import dataclass
from pathlib import Path

# LISTEN, as /proc/net/tcp spells it.
_LISTEN = "0A"


def taken(port: int, host: str = "127.0.0.1") -> bool:
    """Can we bind this port right now?"""
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        s.bind((host, port))
        return False
    except OSError:
        return True
    finally:
        s.close()


def next_free(start: int, tries: int = 10, host: str = "127.0.0.1") -> int:
    """The first free port at or above `start`, within `tries`."""
    for p in range(start, min(start + tries, 65536)):
        if not taken(p, host):
            return p
    return start


@dataclass
class Holder:
    """A process listening on the port we wanted."""

    pid: int
    command: str
    cwd: str = ""

    def __str__(self) -> str:
        """One line."""
        s = f"{self.command} (pid {self.pid})"
        return f"{s} · {self.cwd}" if self.cwd else s


def _inode(port: int) -> str:
    """The socket inode listening on `port`, from /proc/net/tcp{,6}."""
    for name in ("tcp", "tcp6"):
        try:
            lines = Path(f"/proc/net/{name}").read_text().splitlines()[1:]
        except OSError:
            continue
        for line in lines:
            f = line.split()
            if len(f) < 10 or f[3] != _LISTEN:
                continue
            try:
                if int(f[1].rsplit(":", 1)[1], 16) == port:
                    return f[9]
            except (IndexError, ValueError):
                continue
    return ""


def holder(port: int) -> Holder | None:
    ino = _inode(port)
    if not ino:
        return None
    want = f"socket:[{ino}]"
    for entry in Path("/proc").iterdir():
        if not entry.name.isdigit():
            continue
        try:
            fds = list((entry / "fd").iterdir())
        except OSError:
            continue  # not ours, or exited between iterdir and open
        for fd in fds:
            try:
                if os.readlink(fd) != want:
                    continue
            except OSError:
                continue
            return Holder(
                pid=int(entry.name),
                command=_cmdline(entry),
                cwd=_link(entry / "cwd"),
            )
    return None


def _cmdline(proc: Path) -> str:
    """The command, from cmdline if it is there and comm if it is not."""
    try:
        raw = (proc / "cmdline").read_bytes()
    except OSError:
        raw = b""
    if argv := [a for a in raw.decode(errors="replace").split("\0") if a]:
        # Collapsed to one line. A shell one-liner carries its own
        # newlines in argv, and this string goes into a status message
        # that is drawn into a fixed row.
        return " ".join(" ".join(argv).split())[:120]
    try:
        return (proc / "comm").read_text().strip()
    except OSError:
        return "?"


def _link(p: Path) -> str:
    try:
        return os.readlink(p)
    except OSError:
        return ""
