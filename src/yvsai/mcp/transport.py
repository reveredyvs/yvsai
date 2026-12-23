"""Moving JSON-RPC messages to and from an MCP server."""

from __future__ import annotations

import json
import os
import queue
import re
import signal
import subprocess
import threading
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass
from collections import deque
from typing import Any
from collections.abc import Callable

from yvsai.core import trace

DEFAULT_TIMEOUT = 60.0
STDERR_KEEP = 300

# What `abort()` puts on a waiting queue. Its own object rather than None or an
# error envelope.
_STOPPED = object()


class TransportError(Exception):
    """The connection failed: distinct from the server returning an error."""


@dataclass
class Challenge:
    """A `WWW-Authenticate: Bearer` challenge, the parameters sign-in reads
    (RFC 6750 section 3, RFC 9728 section 5.1)."""

    resource_metadata: str = ""
    scope: str = ""
    error: str = ""
    description: str = ""


_TOKEN = r"[!#$%&'*+\-.^_`|~0-9A-Za-z]+"
_NAME = re.compile(rf"[\s,]*({_TOKEN})")
_VALUE = re.compile(r'\s*=\s*("(?:[^"\\]|\\.)*"|[^\s,]*)')


def parse_challenge(header: str) -> Challenge:
    """The Bearer challenge's parameters out of a `WWW-Authenticate` value,
    which may carry other schemes before or after it."""
    params: dict[str, str] = {}
    scheme, i = "", 0
    while i < len(header):
        m = _NAME.match(header, i)
        if not m:
            break
        name, j = m.group(1), m.end()
        v = _VALUE.match(header, j)
        if v and not header[j:].lstrip().startswith("=="):
            if scheme == "bearer":
                value = v.group(1)
                if value.startswith('"'):
                    value = re.sub(r"\\(.)", r"\1", value[1:-1])
                params.setdefault(name.lower(), value)
            i = max(v.end(), j + 1)
        else:
            scheme, i = name.lower(), j
    return Challenge(
        resource_metadata=params.get("resource_metadata", ""),
        scope=params.get("scope", ""),
        error=params.get("error", ""),
        description=params.get("error_description", ""),
    )


class CredentialsRefused(TransportError):
    def __init__(
        self,
        message: str,
        code: int = 401,
        challenge: Challenge | None = None,
        sign_in: bool = False,
    ):
        super().__init__(message)
        self.code = code
        self.challenge = challenge or Challenge()
        # This server signs in, and what it needs is the user signing
        # in (again), never a token typed: the sign-in design's two
        # states.
        self.sign_in = sign_in


class ScopeRefused(TransportError):
    """A 403 with `error="insufficient_scope"`: the token is good and its
    scopes are not enough for this call."""

    def __init__(self, message: str, challenge: Challenge | None = None):
        super().__init__(message)
        self.challenge = challenge or Challenge()


class Stopped(TransportError):
    """Esc landed on a call this server had not answered."""


class Transport(ABC):
    name: str = "mcp"

    # Every server that is up, so the stop key can reach whatever any of
    # them is being waited on for.
    _live: set = set()
    _live_lock = threading.Lock()

    def __init__(self) -> None:
        self._id = 0
        self._id_lock = threading.Lock()
        self.log: deque[str] = deque(maxlen=STDERR_KEEP)
        self.on_notification: Callable[[dict], None] | None = None

    @classmethod
    def abort_inflight(cls) -> None:
        """Stop what every live server is being waited on for."""
        with Transport._live_lock:
            live = tuple(Transport._live)
        for t in live:
            try:
                t.abort()
            except Exception:  # noqa: BLE001
                pass

    @classmethod
    def resume_all(cls) -> None:
        """A new turn."""
        with Transport._live_lock:
            live = tuple(Transport._live)
        for t in live:
            try:
                t.resume()
            except Exception:  # noqa: BLE001
                pass

    @abstractmethod
    def resume(self) -> None:
        """Let this transport take requests again after a stop."""

    @abstractmethod
    def abort(self) -> None:
        """Give up what this transport is waiting for, and say so to the
        server."""

    def _registered(self) -> None:
        with Transport._live_lock:
            Transport._live.add(self)

    def _unregistered(self) -> None:
        with Transport._live_lock:
            Transport._live.discard(self)

    def next_id(self) -> int:
        with self._id_lock:
            self._id += 1
            return self._id

    @abstractmethod
    def start(self) -> None: ...

    @abstractmethod
    def send(self, msg: dict, timeout: float = DEFAULT_TIMEOUT) -> dict:
        """Send a request, return the response envelope (result or error)."""

    @abstractmethod
    def notify(self, msg: dict) -> None: ...

    @abstractmethod
    def close(self) -> None: ...

    @property
    def alive(self) -> bool:
        return True

    def note(self, line: str) -> None:
        self.log.append(line)


def _end_group(pgid: int) -> None:
    """TERM, a moment, then KILL to a process group, whoever is left in it."""
    for sig, wait in ((signal.SIGTERM, 0.5), (signal.SIGKILL, 0.0)):
        try:
            os.killpg(pgid, sig)
        except (OSError, ProcessLookupError):
            return
        time.sleep(wait)


class StdioTransport(Transport):
    """An MCP server run as a child process, spoken to over its pipes."""

    def __init__(
        self,
        name: str,
        command: list[str],
        env: dict[str, str] | None = None,
        cwd: str = "",
        inherit: bool = True,
        end_tree: bool = False,
    ):
        super().__init__()
        self.name = name
        self.command = command
        self.env = env or {}
        self.cwd = cwd or None
        # False: `env` is the whole environment, not an overlay on this
        # process's
        self.inherit = inherit
        # True: closing ends the server's whole process group even
        # after its first process has exited
        self.end_tree = end_tree
        self._proc: subprocess.Popen | None = None
        self._pending: dict[Any, queue.Queue] = {}
        self._lock = threading.Lock()
        self._write_lock = threading.Lock()
        self._threads: list[threading.Thread] = []
        self._stopping = False

    # -- lifecycle --------------------------------------------------------

    def start(self) -> None:
        if self._proc is not None:
            return
        env = dict(os.environ) if self.inherit else {}
        env.update({k: str(v) for k, v in self.env.items()})
        env.setdefault("NO_COLOR", "1")
        try:
            self._proc = subprocess.Popen(
                self.command,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                env=env,
                cwd=self.cwd,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
                # Its own process group, so shutdown can signal
                # the whole tree. npx spawns node; terminating
                # only npx orphans the server.
                start_new_session=True,
            )
        except (OSError, ValueError) as e:
            raise TransportError(f"could not start {self.name}: {e}") from e
        self._spawn(self._read_stdout, "stdout")
        self._spawn(self._read_stderr, "stderr")
        self._registered()
        trace.event(
            "mcp_start",
            server=self.name,
            command=self.command,
            pid=self._proc.pid,
        )

    def _spawn(self, fn: Callable, what: str) -> None:
        th = threading.Thread(
            target=fn, name=f"mcp-{self.name}-{what}", daemon=True
        )
        th.start()
        self._threads.append(th)

    @property
    def alive(self) -> bool:
        return self._proc is not None and self._proc.poll() is None

    def close(self) -> None:
        """Shut down the way the specification asks: stdin, then signals."""
        self._stopping = True
        self._unregistered()
        proc, self._proc = self._proc, None
        if proc is None:
            return
        try:
            if proc.stdin:
                proc.stdin.close()
        except OSError:
            pass
        for sig, grace in (
            (None, 2.0),
            (signal.SIGTERM, 2.0),
            (signal.SIGKILL, 1.0),
        ):
            if sig is not None and proc.poll() is None:
                try:
                    os.killpg(os.getpgid(proc.pid), sig)
                except (OSError, ProcessLookupError):
                    pass
            try:
                proc.wait(timeout=grace)
                break
            except subprocess.TimeoutExpired:
                continue
        if self.end_tree:
            _end_group(proc.pid)
        for pipe in (proc.stdout, proc.stderr):
            try:
                if pipe:
                    pipe.close()
            except OSError:
                pass
        # Wake anything still blocked on a reply it will never get.
        with self._lock:
            waiters, self._pending = list(self._pending.values()), {}
        for q in waiters:
            q.put({"error": {"code": 0, "message": "server stopped"}})
        trace.event("mcp_stop", server=self.name)

    # -- reading ----------------------------------------------------------

    def _read_stdout(self) -> None:
        proc = self._proc
        if proc is None or proc.stdout is None:
            return
        for line in proc.stdout:
            line = line.strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except json.JSONDecodeError:
                # Servers that print a banner or a warning to
                # stdout are common and are not fatal
                self.note(f"[non-json stdout] {line[:200]}")
                continue
            self._deliver(msg)
        if not self._stopping:
            self.note("[stdout closed — server exited]")
            with self._lock:
                waiters, self._pending = list(self._pending.values()), {}
            for q in waiters:
                q.put({"error": {"code": 0, "message": "server exited"}})

    def _deliver(self, msg: Any) -> None:
        if isinstance(msg, list):  # batch response
            for m in msg:
                self._deliver(m)
            return
        if not isinstance(msg, dict):
            return
        rid = msg.get("id")
        if rid is None:
            # A notification, or a server-initiated request we do
            # not answer.
            if self.on_notification and msg.get("method"):
                try:
                    self.on_notification(msg)
                except Exception:  # noqa: BLE001
                    pass
            return
        with self._lock:
            q = self._pending.pop(rid, None)
        if q is not None:
            q.put(msg)
        else:
            # A reply to something we stopped waiting for.
            self.note(f"[late reply to id {rid}]")

    def _read_stderr(self) -> None:
        proc = self._proc
        if proc is None or proc.stderr is None:
            return
        for line in proc.stderr:
            line = line.rstrip()
            if line:
                self.note(line[:500])
        # Deliberately no trace event per line: a chatty server would
        # fill the trace with its own logs and bury the harness events
        # it exists for.

    # -- writing ----------------------------------------------------------

    def _write(self, msg: dict) -> None:
        proc = self._proc
        if proc is None or proc.stdin is None or proc.poll() is not None:
            raise TransportError(f"{self.name} is not running")
        blob = json.dumps(msg) + "\n"
        with self._write_lock:
            try:
                proc.stdin.write(blob)
                proc.stdin.flush()
            except (OSError, ValueError) as e:
                raise TransportError(f"{self.name}: {e}") from e

    def notify(self, msg: dict) -> None:
        try:
            self._write(msg)
        except TransportError:
            pass  # a notification has no reply and no recourse

    def send(self, msg: dict, timeout: float = DEFAULT_TIMEOUT) -> dict:
        rid = msg.get("id")
        q: queue.Queue = queue.Queue(maxsize=1)
        with self._lock:
            self._pending[rid] = q
        try:
            self._write(msg)
        except TransportError:
            with self._lock:
                self._pending.pop(rid, None)
            raise
        try:
            got = q.get(timeout=timeout)
        except queue.Empty:
            with self._lock:
                self._pending.pop(rid, None)
            self._cancel(rid, "timeout")
            raise TransportError(
                f"{self.name} did not answer {msg.get('method')} "
                f"within {timeout:.0f}s"
            ) from None
        if got is _STOPPED:
            # `abort()` put that there rather than the reader
            # thread.
            raise Stopped(f"{self.name}: stopped")
        return got

    def resume(self) -> None:
        """Nothing to clear here, and that is worth saying."""

    def _cancel(self, rid, reason: str) -> None:
        """Tell the server to stop working on a request."""
        self.notify(
            {
                "jsonrpc": "2.0",
                "method": "notifications/cancelled",
                "params": {"requestId": rid, "reason": reason},
            }
        )

    def abort(self) -> None:
        """Esc."""
        with self._lock:
            pending = list(self._pending.items())
            self._pending.clear()
        for rid, q in pending:
            self._cancel(rid, "stopped")
            try:
                q.put_nowait(_STOPPED)
            except queue.Full:  # pragma: no cover
                pass
