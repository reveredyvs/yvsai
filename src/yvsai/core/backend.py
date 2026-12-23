"""Where a tool's file and process work actually happens."""

from __future__ import annotations

import errno
import os
import signal
import stat as _stat
import subprocess
import threading
import time
from dataclasses import dataclass
from typing import Protocol

from yvsai import paths


@dataclass(frozen=True, slots=True)
class Stat:
    """One round trip's worth of answers about a path."""

    exists: bool = False
    is_file: bool = False
    is_dir: bool = False
    size: int = 0
    mtime_ns: int = 0
    mode: int = 0


class Proc(Protocol):
    """A running command, however it is running."""

    pid: int
    log: str

    def poll(self) -> int | None: ...

    def wait(self, timeout: float) -> int | None: ...

    def kill(self) -> None: ...

    def read_new(self) -> bytes: ...


class FsBackend(Protocol):
    def read(self, path: str, offset: int = 0, limit: int = -1) -> bytes: ...

    def write(self, path: str, data: bytes, append: bool = False) -> None: ...

    def stat(self, path: str) -> Stat: ...

    def list(self, path: str) -> list[str]: ...

    def mkdir(self, path: str, parents: bool = True) -> None: ...

    def remove(self, path: str) -> None: ...

    def rename(self, src: str, dst: str) -> None: ...

    def walk(
        self,
        root: str,
        skip: frozenset[str],
        cap: int,
        names: str | None = None,
        ignore_case: bool = False,
        budget_s: float = 6.0,
    ) -> list[str]: ...


class ExecBackend(Protocol):
    def spawn(
        self,
        argv: list[str],
        cwd: str | None,
        env: dict[str, str] | None,
        log: str | None = None,
        stdin_devnull: bool = True,
    ) -> Proc: ...


class LocalProc:
    def __init__(self, proc: subprocess.Popen, log: str) -> None:
        self._p = proc
        self.log = log
        self._read_to = 0
        self.pid = proc.pid

    def poll(self) -> int | None:
        return self._p.poll()

    def wait(self, timeout: float) -> int | None:
        """The exit code, or None if it is still running when time runs out."""
        try:
            return self._p.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            return None

    def kill(self) -> None:
        """SIGTERM the whole process group, falling back to the child alone."""
        try:
            os.killpg(os.getpgid(self._p.pid), signal.SIGTERM)
        except Exception:  # noqa: BLE001
            try:
                self._p.kill()
            except Exception:  # noqa: BLE001
                pass

    def read_new(self) -> bytes:
        try:
            with open(self.log, "rb") as fh:
                fh.seek(self._read_to)
                out = fh.read()
                self._read_to += len(out)
                return out
        except OSError:
            return b""


class LocalBackend:
    """This machine."""

    # -- files ------------------------------------------------------------

    def read(self, path: str, offset: int = 0, limit: int = -1) -> bytes:
        """The bytes of a REGULAR file, judged on the descriptor read."""
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOCTTY)
        try:
            mode = os.fstat(fd).st_mode
            if _stat.S_ISDIR(mode):
                raise IsADirectoryError(
                    errno.EISDIR, os.strerror(errno.EISDIR), path
                )
            if not _stat.S_ISREG(mode):
                raise OSError(
                    errno.EINVAL,
                    "not a regular file (a pipe, socket or device), so "
                    "not read",
                    path,
                )
            fh = os.fdopen(fd, "rb")
        except BaseException:
            os.close(fd)
            raise
        with fh:
            if offset:
                fh.seek(offset)
            return fh.read() if limit < 0 else fh.read(limit)

    @staticmethod
    def _for_writing(path: str, flags: int, what: str) -> int:
        """A descriptor to write a REGULAR file through, or OSError."""
        refused = OSError(
            errno.EINVAL,
            f"{what} is not a regular file (a pipe, socket or device), "
            "so nothing was written",
            path,
        )
        try:
            fd = os.open(
                path,
                flags | os.O_WRONLY | os.O_CREAT | os.O_NONBLOCK | os.O_NOCTTY,
                0o666,
            )
        except OSError as e:
            if e.errno == errno.ENXIO:
                raise refused from None
            raise
        try:
            regular = _stat.S_ISREG(os.fstat(fd).st_mode)
        except BaseException:
            os.close(fd)
            raise
        if not regular:
            os.close(fd)
            raise refused
        return fd

    def write(self, path: str, data: bytes, append: bool = False) -> None:
        """Whole and atomic, or appended in place."""
        if append:
            fd = self._for_writing(path, os.O_APPEND, "it")
            with os.fdopen(fd, "ab") as fh:
                fh.write(data)
            return
        # The target's own mode, captured before it is replaced.
        st = self.stat(path)
        mode = (st.mode & 0o777) if st.exists else None
        tmp = path + ".tmp"
        fd = self._for_writing(tmp, os.O_TRUNC, "its staging name")
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        if mode is not None:
            os.chmod(tmp, mode)
        # Atomicity is not durability. os.replace guarantees a reader
        # never sees a half file. Without these, a crash can lose the
        # write entirely.
        fd = os.open(tmp, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
        os.replace(tmp, path)
        try:
            dfd = os.open(os.path.dirname(path) or ".", os.O_RDONLY)
            try:
                os.fsync(dfd)
            finally:
                os.close(dfd)
        except OSError:
            pass  # some filesystems cannot fsync a directory

    def stat(self, path: str) -> Stat:
        try:
            st = os.stat(path)
        except OSError:
            return Stat()
        return Stat(
            exists=True,
            is_file=_stat.S_ISREG(st.st_mode),
            is_dir=_stat.S_ISDIR(st.st_mode),
            size=st.st_size,
            mtime_ns=st.st_mtime_ns,
            mode=st.st_mode,
        )

    def list(self, path: str) -> list[str]:
        try:
            return sorted(os.listdir(path))
        except OSError:
            return []

    def mkdir(self, path: str, parents: bool = True) -> None:
        if parents:
            os.makedirs(path, exist_ok=True)
        else:
            os.mkdir(path)

    def remove(self, path: str) -> None:
        try:
            os.unlink(path)
        except OSError:
            pass

    def rename(self, src: str, dst: str) -> None:
        os.replace(src, dst)

    def walk(
        self,
        root: str,
        skip: frozenset[str],
        cap: int,
        names: str | None = None,
        ignore_case: bool = False,
        budget_s: float = 6.0,
        prune: frozenset[str] = frozenset(),
    ) -> list[str]:
        """Files under `root`, never descending into a skipped directory."""
        import fnmatch as _fn

        pat = names.lower() if (names and ignore_case) else names
        deadline = time.monotonic() + budget_s
        out: list[str] = []
        for base, dirs, files in os.walk(root, followlinks=False):
            dirs[:] = [
                d
                for d in dirs
                if d not in skip
                and not d.startswith(".")
                and not (prune and os.path.join(base, d) in prune)
            ]
            for f in files:
                if pat is not None and not _fn.fnmatch(
                    f.lower() if ignore_case else f, pat
                ):
                    continue
                if prune and os.path.join(base, f) in prune:
                    continue
                out.append(os.path.join(base, f))
                if len(out) >= cap:
                    return out
            if time.monotonic() > deadline:
                return out
        return out

    # -- processes --------------------------------------------------------

    def spawn(
        self,
        argv: list[str],
        cwd: str | None,
        env: dict[str, str] | None,
        log: str | None = None,
        stdin_devnull: bool = True,
    ) -> LocalProc:
        """Run `argv`, with its output going to `log`."""
        if log is None:
            import tempfile

            fd, log = tempfile.mkstemp(prefix="yvsai-exec-", suffix=".log")
            os.close(fd)
        with open(log, "wb") as fh:
            proc = subprocess.Popen(
                argv,
                stdin=subprocess.DEVNULL if stdin_devnull else None,
                stdout=fh,
                stderr=subprocess.STDOUT,
                cwd=cwd,
                # Through `child_env`, so a job or a subagent
                # started inside a session lands in THAT
                # session's directories.
                env=paths.child_env(env),
                # Its own session, so a kill reaches the whole
                # pipeline rather than orphaning everything
                # downstream of the first process.
                start_new_session=True,
            )
        return LocalProc(proc, log)


_active: FsBackend | ExecBackend = LocalBackend()
_cwd: str | None = None
# One process, N sessions, a thread per turn. A single process-wide working
# directory in that shape is not a tidiness problem.
_local = threading.local()


def set_cwd(path: str | None) -> None:
    """Where relative paths resolve."""
    global _cwd
    _cwd = path


def set_thread_cwd(path: str | None) -> None:
    """Where they resolve for THIS THREAD, above the process's value."""
    _local.cwd = str(path) if path else None


def cwd() -> str | None:
    """The working directory in force: the thread's, else the process's."""
    return getattr(_local, "cwd", None) or _cwd


def resolve(path: str) -> str:
    """A path the backend can act on: absolute, expanded, anchored."""
    p = os.path.expanduser(str(path))
    if os.path.isabs(p):
        return os.path.normpath(p)
    return os.path.normpath(os.path.join(cwd() or os.getcwd(), p))


def active():
    """The backend in force."""
    return _active


def configure(backend) -> None:
    """Set the backend for this process."""
    global _active
    _active = backend


def is_local() -> bool:
    """Is the filesystem under this backend also this process's own?"""
    return isinstance(_active, LocalBackend)


def spill_dir() -> str:
    """Where a tool result too large for the window is kept."""
    getter = getattr(_active, "spill_dir", None)
    if getter is not None:
        return getter()
    from yvsai import paths

    return str(paths.session_results_dir())
