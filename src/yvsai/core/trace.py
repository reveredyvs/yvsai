"""A structured trace of everything the harness does."""

from __future__ import annotations

import contextlib
import functools
import json
import re
import atexit
import threading
import time
from pathlib import Path
from typing import Any

from yvsai import paths

MAX_BYTES = 5 * 1024 * 1024
MAX_VALUE = 400  # per-field truncation

# Anything matching these is replaced before it is written. The trace is a file
# people share; a key that reaches it is a key that leaks.
_SECRET_KEY = re.compile(
    r"(key|token|secret|password|passwd|auth|bearer|credential)", re.I
)
# A JWT starts only where a run of its own characters starts.
_SECRET_VALUE = re.compile(
    r"(sk-[A-Za-z0-9_-]{16,}|ghp_[A-Za-z0-9]{20,}|xox[baprs]-[A-Za-z0-9-]{10,}"
    r"|AKIA[0-9A-Z]{16}"
    r"|(?<![A-Za-z0-9_-])eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,})"
)

# Credentials passed inline on a command line are not token-shaped and would
# otherwise sail past the patterns above
_SECRET_FLAG = re.compile(
    r"(?<![\w-])(-{1,2}(?:password|passwd|api[-_]?key|secret|token|pass"
    r"|user|p|u)[= ]?)(\S+)",
    re.I,
)


def _flag_value(m: re.Match) -> str:
    """A flag's value cut, unless the "value" is the rest of an option's name."""
    name, value = m.group(1), m.group(2)
    glued = not name.endswith((" ", "="))
    if glued and not (
        name.strip("-").lower() == "p"
        and not name.startswith("--")
        and any(c.isdigit() for c in value)
    ):
        return m.group(0)
    return name + "[redacted]"


def _clean(value: Any, key: str = "") -> Any:
    if isinstance(value, dict):
        return {k: _clean(v, k) for k, v in list(value.items())[:40]}
    if isinstance(value, (list, tuple)):
        return [_clean(v) for v in list(value)[:40]]
    if not isinstance(value, str):
        return value
    if key and _SECRET_KEY.search(key):
        return "[redacted]"
    s = _SECRET_VALUE.sub("[redacted]", value)
    s = _SECRET_FLAG.sub(_flag_value, s)
    return s if len(s) <= MAX_VALUE else s[:MAX_VALUE] + "…"


# The keys this program owns on every row. A field of the same name is the
# caller's, and it gets a trailing underscore rather than the key.
_RESERVED = frozenset({"t", "kind", "s"})


class Tracer:
    def __init__(self) -> None:
        self._fh = None
        self._lock = threading.Lock()
        self._path: Path | None = None
        self.enabled = True
        self.session = ""

    def close(self) -> None:
        """Release the handle."""
        with self._lock:
            fh, self._fh = self._fh, None
        if fh is not None:
            try:
                fh.close()
            except OSError:
                pass

    def path(self) -> Path:
        if self._path is None:
            self._path = paths.session_trace_file()
        return self._path

    def _open(self):
        if self._fh is not None:
            return self._fh
        p = self.path()
        p.parent.mkdir(parents=True, exist_ok=True)
        try:
            if p.exists() and p.stat().st_size > MAX_BYTES:
                p.replace(p.with_suffix(".jsonl.1"))
        except OSError:
            pass
        self._fh = open(p, "a", buffering=1)  # line-buffered
        return self._fh

    def event(self, _kind: str, **fields: Any) -> None:
        """Record one event."""
        if not self.enabled:
            return
        try:
            rec = {
                "t": round(time.time(), 3),
                "kind": _kind,
                "s": self.session,
            }
            for k, v in fields.items():
                rec[f"{k}_" if k in _RESERVED else k] = _clean(v, k)
            with self._lock:
                self._open().write(json.dumps(rec, default=str) + "\n")
        except Exception:  # noqa: BLE001
            pass  # a broken trace must not break the session

    def tail(self, n: int = 40, kind: str = "") -> list[dict]:
        try:
            lines = self.path().read_text(errors="replace").splitlines()
        except OSError:
            return []
        out = []
        for line in reversed(lines):
            try:
                rec = json.loads(line)
            except json.JSONDecodeError:
                continue
            if kind and rec.get("kind") != kind:
                continue
            out.append(rec)
            if len(out) >= n:
                break
        return list(reversed(out))

    def size(self) -> int:
        try:
            return self.path().stat().st_size
        except OSError:
            return 0


tracer = Tracer()


def event(_kind: str, **fields: Any) -> None:
    tracer.event(_kind, **fields)


SLOW_S = 1.0


@contextlib.contextmanager
def slow(what: str, **fields: Any):
    """Time the block; past `SLOW_S`, one row naming `what` and its seconds."""
    t0 = time.monotonic()
    try:
        yield
    finally:
        took = time.monotonic() - t0
        if took >= SLOW_S:
            event("slow", what=what, secs=round(took, 2), **fields)


def timed(what: str):
    """`slow` as a decorator, for a wait that is a whole function."""

    def deco(fn):
        @functools.wraps(fn)
        def wrapper(*a, **k):
            with slow(what):
                return fn(*a, **k)

        wrapper.__slow__ = what
        return wrapper

    return deco


atexit.register(tracer.close)
