"""Updates taken off Telegram, written down before they are acknowledged."""

from __future__ import annotations

import json
import os
import stat
import threading
from pathlib import Path

from yvsai import paths

MAX_FAILURES = 3

_LOCK = threading.Lock()


def write_private(path: Path, data: bytes) -> None:
    """`data` at `path`, owner-only, whole or not at all: written to a new file
    beside it, fsync'd, renamed over it, and the folder fsync'd so the rename
    itself survives a power cut."""
    path.parent.mkdir(parents=True, exist_ok=True)
    os.chmod(path.parent, 0o700)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}")
    fd = os.open(
        tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600
    )
    try:
        os.write(fd, data)
        os.fsync(fd)
    finally:
        os.close(fd)
    os.replace(tmp, path)
    folder = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(folder)
    finally:
        os.close(folder)


def read_private(path: Path) -> bytes | None:
    """The bytes at `path`, or None where there is no regular file there."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        return None
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return None
        chunks = []
        while chunk := os.read(fd, 1 << 16):
            chunks.append(chunk)
        return b"".join(chunks)
    finally:
        os.close(fd)


def _dir() -> Path:
    return paths.telegram_queue_dir()


def _entry(update_id: int) -> Path:
    return _dir() / f"{int(update_id)}.json"


def _offset_file() -> Path:
    return _dir() / "offset.json"


def _set_aside(path: Path, entry: dict) -> None:
    write_private(_dir() / "failed" / path.name, json.dumps(entry).encode())
    path.unlink(missing_ok=True)


def next_offset() -> int:
    """One past the highest update id ever written down: what the next
    `getUpdates` passes, which acknowledges everything below it."""
    raw = read_private(_offset_file())
    try:
        return max(0, int(json.loads(raw)["next_offset"])) if raw else 0
    except (ValueError, KeyError, TypeError):
        return 0


def put(update: dict) -> None:
    """Write `update` down, and move the offset past it."""
    uid = int(update["update_id"])
    with _LOCK:
        offset = next_offset()
        if uid < offset or _entry(uid).exists():
            return
        entry = {"update": update, "failures": 0, "why": []}
        write_private(_entry(uid), json.dumps(entry).encode())
        write_private(
            _offset_file(), json.dumps({"next_offset": uid + 1}).encode()
        )


def pending() -> list[dict]:
    """Every update written down and not yet handled, oldest first."""
    found: list[tuple[int, dict]] = []
    with _LOCK:
        try:
            names = os.listdir(_dir())
        except OSError:
            return []
        for name in names:
            stem, dot, ext = name.partition(".")
            if ext != "json" or not dot or not stem.isdigit():
                continue
            path = _dir() / name
            if path.is_symlink():
                continue
            raw = read_private(path)
            try:
                entry = json.loads(raw or b"")
                update = entry["update"]
                if int(update["update_id"]) != int(stem):
                    raise ValueError("the id is not the file's")
            except (ValueError, KeyError, TypeError):
                _set_aside(
                    path, {"raw": (raw or b"").decode("utf-8", "replace")}
                )
                continue
            found.append((int(stem), update))
    return [u for _, u in sorted(found, key=lambda x: x[0])]


def route(update_id: int, where: dict) -> None:
    path = _entry(update_id)
    with _LOCK:
        raw = read_private(path)
        try:
            entry = json.loads(raw) if raw else None
            entry["routed"] = where
        except (ValueError, TypeError):
            return
        write_private(path, json.dumps(entry).encode())


def routed(update_id: int) -> dict | None:
    """Where the update was handed before, or None where it never was."""
    with _LOCK:
        raw = read_private(_entry(update_id))
    try:
        where = json.loads(raw)["routed"] if raw else None
    except (ValueError, KeyError, TypeError):
        return None
    return where if isinstance(where, dict) else None


def done(update_id: int) -> None:
    with _LOCK:
        _entry(update_id).unlink(missing_ok=True)


def failed(update_id: int, why: str) -> bool:
    """Handling the update failed, for `why`."""
    path = _entry(update_id)
    with _LOCK:
        raw = read_private(path)
        try:
            entry = json.loads(raw) if raw else None
            entry["failures"] = int(entry.get("failures", 0)) + 1
        except (ValueError, TypeError, AttributeError):
            return False
        entry.setdefault("why", []).append(str(why)[:400])
        if entry["failures"] >= MAX_FAILURES:
            _set_aside(path, entry)
            return True
        write_private(path, json.dumps(entry).encode())
        return False


def failed_ids() -> list[int]:
    """The ids moved to `failed/`, for status to name."""
    try:
        names = os.listdir(_dir() / "failed")
    except OSError:
        return []
    return sorted(
        int(n.partition(".")[0])
        for n in names
        if n.partition(".")[0].isdigit()
    )
