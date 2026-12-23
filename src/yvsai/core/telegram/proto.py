"""What a session and the phone daemon say to each other."""

from __future__ import annotations

import json
import os
import secrets
import socket
import struct

from yvsai import paths

PROTO = 1
MAX_LINE = 1 << 20

ROLES = ("terminal", "headless", "cron")


class ProtoError(ValueError):
    """A line that is too long or is not one JSON object."""


def encode(msg: dict) -> bytes:
    """One message as one line."""
    data = (
        json.dumps(msg, separators=(",", ":"), ensure_ascii=False).encode(
            "utf-8"
        )
        + b"\n"
    )
    if len(data) > MAX_LINE:
        raise ProtoError(f"a line of {len(data)} bytes is over {MAX_LINE}")
    return data


class Reader:
    """Splits a byte stream into messages."""

    def __init__(self) -> None:
        self._buf = bytearray()

    def feed(self, data: bytes) -> list[dict]:
        self._buf += data
        out: list[dict] = []
        while True:
            nl = self._buf.find(b"\n")
            if nl < 0:
                if len(self._buf) > MAX_LINE:
                    self._buf.clear()
                    raise ProtoError(f"no line end in {MAX_LINE} bytes")
                return out
            line = bytes(self._buf[:nl])
            del self._buf[: nl + 1]
            if len(line) > MAX_LINE:
                raise ProtoError(f"a line of {len(line)} bytes is too long")
            if not line.strip():
                continue
            try:
                msg = json.loads(line)
            except ValueError as e:
                raise ProtoError(f"not JSON: {e}") from None
            if not isinstance(msg, dict) or not isinstance(msg.get("t"), str):
                raise ProtoError("not a message object")
            out.append(msg)


# Client → daemon. The value is the fields a message of that verb must carry;
# anything else it carries is optional (see the plan's verb list).
IN: dict[str, frozenset[str]] = {
    "hello": frozenset({"role", "v", "version", "key", "pid"}),
    "claim": frozenset({"conv"}),
    "release": frozenset(),
    "conv": frozenset({"conv"}),
    "turn": frozenset({"phase", "turn"}),
    "progress": frozenset({"turn", "ev"}),
    "say": frozenset({"id", "text"}),
    # The end of a `say`'s wait for a reply: it ends the slot and speaks
    # for nobody.
    "say_close": frozenset({"id"}),
    "file": frozenset({"id", "path"}),
    "card": frozenset({"id", "kind"}),
    "card_close": frozenset({"id", "choice", "by"}),
    "watch": frozenset({"on"}),
    "page": frozenset({"name", "snap"}),
    "cron": frozenset({"id", "task", "text"}),
    "pairing": frozenset({"id"}),
    "status": frozenset({"id"}),
    "shutdown": frozenset(),
    "ping": frozenset({"id"}),
    "took": frozenset({"update"}),
    "held": frozenset({"update"}),
}

# Daemon → client.
OUT: dict[str, frozenset[str]] = {
    "welcome": frozenset({"v", "version", "lease"}),
    "refused": frozenset({"why"}),
    "lease": frozenset({"uuid", "ok"}),
    "phone_message": frozenset({"mid", "text", "sent_at"}),
    "said": frozenset({"id", "ok"}),
    "reply": frozenset({"id", "text"}),
    "answer": frozenset({"id", "choice"}),
    "stop": frozenset(),
    "yield": frozenset(),
    "bridge_off": frozenset(),
    "want_page": frozenset({"name"}),
    "pairing": frozenset({"id", "link"}),
    "paired": frozenset({"chat"}),
    "status": frozenset({"id"}),
    "pong": frozenset({"id"}),
}


def check(msg: dict, table: dict) -> str | None:
    """Why `msg` is not a message of `table`, or None when it is."""
    verb = msg.get("t")
    if verb not in table:
        return f"unknown verb {verb!r}"
    missing = sorted(f for f in table[verb] if f not in msg)
    if missing:
        return f"{verb} without {', '.join(missing)}"
    if verb == "hello" and msg.get("role") not in ROLES:
        return f"hello with role {msg.get('role')!r}"
    return None


def make_key() -> str:
    """A fresh socket key, written owner-only and returned."""
    key = secrets.token_hex(32)
    path = paths.telegram_socket_key()
    path.parent.mkdir(parents=True, exist_ok=True)
    os.chmod(path.parent, 0o700)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        os.write(fd, key.encode())
        os.fsync(fd)
    finally:
        os.close(fd)
    os.replace(tmp, path)
    return key


def read_key() -> str | None:
    """The live key, or None where there is none or it is not one."""
    try:
        fd = os.open(paths.telegram_socket_key(), os.O_RDONLY | os.O_NOFOLLOW)
    except OSError:
        return None
    try:
        raw = os.read(fd, 256).decode("ascii", "replace").strip()
    finally:
        os.close(fd)
    if len(raw) == 64 and all(c in "0123456789abcdef" for c in raw):
        return raw
    return None


def connect(timeout: float = 2.0) -> socket.socket:
    """A connection to the running daemon."""
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    sock.settimeout(timeout)
    try:
        sock.connect(str(paths.telegram_socket()))
    except OSError:
        sock.close()
        raise
    return sock


def peer_uid(sock: socket.socket) -> int | None:
    """The uid of the process at the other end, off the kernel, or None where
    it cannot say."""
    try:
        cred = sock.getsockopt(
            socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i")
        )
    except (OSError, AttributeError):
        return None
    _pid, uid, _gid = struct.unpack("3i", cred)
    return uid


def hello(role: str, conv: dict | None, launch: str | None = None) -> dict:
    """The first line a client sends."""
    from yvsai import __version__

    msg = {
        "t": "hello",
        "role": role,
        "v": PROTO,
        "version": __version__,
        "key": read_key() or "",
        "pid": os.getpid(),
    }
    if conv is not None:
        msg["conv"] = conv
    if launch:
        msg["launch"] = launch
    return msg
