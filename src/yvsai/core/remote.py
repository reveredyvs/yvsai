"""The client half of the sandbox contract."""

from __future__ import annotations

import socket
import threading
import time

from yvsai.core import wire
from yvsai.core.backend import Stat

# Where a spilled tool result goes inside the sandbox. `overflow` tells the
# model to grep that file, and the tools that grep run in the guest.
GUEST_SPILL_DIR = "/workspace/.state/results"


class RemoteError(RuntimeError):
    """The guest answered with an error, or could not be reached."""


class RemoteProc:
    """A process running in the sandbox, addressed by its guest pid."""

    def __init__(self, backend: RemoteBackend, pid: int, log: str) -> None:
        self._b = backend
        self.pid = pid
        self.log = log

    def poll(self) -> int | None:
        return self._b.call("poll", pid=self.pid)["code"]

    def wait(self, timeout: float) -> int | None:
        """Polled rather than blocking."""
        deadline = time.monotonic() + timeout
        while True:
            code = self.poll()
            if code is not None:
                return code
            if time.monotonic() >= deadline:
                return None
            time.sleep(0.05)

    def kill(self) -> None:
        self._b.call("kill", pid=self.pid)

    def read_new(self) -> bytes:
        return self._b.call("read_out", pid=self.pid)["data"]


class RemoteBackend:
    """The client half of the sandbox contract."""

    def __init__(self, socket_path: str, spill_dir: str | None = None) -> None:
        self._sock = socket.socket(socket.AF_UNIX)
        self._sock.connect(socket_path)
        self._rf = self._sock.makefile("rb")
        self._lock = threading.Lock()
        self._spill = spill_dir or GUEST_SPILL_DIR

    def close(self) -> None:
        try:
            self._rf.close()
        finally:
            self._sock.close()

    def call(self, op: str, **kw) -> dict:
        """One request, one reply, held against the next caller."""
        with self._lock:
            try:
                self._sock.sendall(wire.encode(op, **kw))
                # read_frame, not readline: the bound has to be
                # applied before the bytes are in memory, and
                # the guest is the side a tenant is root on.
                line = wire.read_frame(self._rf)
            except OSError as e:
                raise RemoteError(f"the sandbox is unreachable: {e}") from None
        if line is None:
            raise RemoteError("the sandbox closed the connection")
        resp = wire.decode(line)
        if "error" in resp:
            raise RemoteError(resp["error"])
        return resp

    def spill_dir(self) -> str:
        return self._spill

    # -- files ------------------------------------------------------------

    def read(self, path: str, offset: int = 0, limit: int = -1) -> bytes:
        return self.call("read", path=path, offset=offset, limit=limit)["data"]

    def write(self, path: str, data: bytes, append: bool = False) -> None:
        self.call("write", path=path, data=data, append=append)

    def stat(self, path: str) -> Stat:
        r = self.call("stat", path=path)
        return Stat(
            exists=r["exists"],
            is_file=r["is_file"],
            is_dir=r["is_dir"],
            size=r["size"],
            mtime_ns=r["mtime_ns"],
            mode=r["mode"],
        )

    def list(self, path: str) -> list[str]:
        return self.call("list", path=path)["names"]

    def mkdir(self, path: str, parents: bool = True) -> None:
        self.call("mkdir", path=path)

    def remove(self, path: str) -> None:
        self.call("remove", path=path)

    def rename(self, src: str, dst: str) -> None:
        self.call("rename", src=src, dst=dst)

    def walk(
        self,
        root: str,
        skip: frozenset[str],
        cap: int,
        names: str | None = None,
        ignore_case: bool = False,
        budget_s: float = 6.0,
    ) -> list[str]:
        return self.call(
            "walk",
            root=root,
            skip=sorted(skip),
            cap=cap,
            names=names,
            ignore_case=ignore_case,
            budget_s=budget_s,
        )["paths"]

    # -- processes --------------------------------------------------------

    def spawn(
        self,
        argv: list[str],
        cwd: str | None,
        env: dict[str, str] | None,
        log: str | None = None,
        stdin_devnull: bool = True,
    ) -> RemoteProc:
        r = self.call(
            "spawn",
            argv=list(argv),
            cwd=cwd,
            env=env,
            log=log,
            stdin_devnull=stdin_devnull,
        )
        return RemoteProc(self, r["pid"], r["log"])
