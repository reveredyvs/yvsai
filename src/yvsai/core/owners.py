"""Who is using a shared resource, and who gets to stop it."""

from __future__ import annotations

import fcntl
import json
import os
import re
from pathlib import Path

from yvsai import paths


# What release() answers.
STOP = "stop"
STILL_IN_USE = "still-in-use"  # someone else is using it
ADOPTED = "adopted"
GONE = "gone"

_SAFE = re.compile(r"[^A-Za-z0-9._-]+")


def path_for(name: str) -> Path:
    """The file for one resource."""
    safe = _SAFE.sub("-", str(name)).strip("-") or "unnamed"
    return paths.owners_dir() / f"{safe}.json"


def _alive(pid: int) -> bool:
    """Whether a pid is a live process we could signal."""
    try:
        os.kill(int(pid), 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except (OverflowError, ValueError, TypeError):
        return False
    return True


def _blank() -> dict:
    return {
        "resource_pid": None,
        "started_by": None,
        "users": [],
        "adopted": False,
    }


def _load(path: Path) -> dict:
    """Read one, tolerating anything."""
    try:
        data = json.loads(path.read_text() or "{}")
    except (OSError, ValueError):
        return _blank()
    if not isinstance(data, dict):
        return _blank()
    out = _blank()
    rp = data.get("resource_pid")
    out["resource_pid"] = int(rp) if isinstance(rp, int) else None
    sb = data.get("started_by")
    out["started_by"] = int(sb) if isinstance(sb, int) else None
    users = data.get("users")
    if isinstance(users, list):
        out["users"] = [int(u) for u in users if isinstance(u, int)]
    out["adopted"] = bool(data.get("adopted"))
    return out


def _save(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2))
    os.replace(tmp, path)


def _tidy(data: dict) -> dict:
    """Drop dead pids, and move ownership if the starter is one of them."""
    data["users"] = [p for p in dict.fromkeys(data["users"]) if _alive(p)]
    sb = data["started_by"]
    if sb is not None and not _alive(sb):
        data["started_by"] = data["users"][0] if data["users"] else None
        # None here means orphaned, not adopted.
    return data


class _Locked:
    """Read-modify-write under an exclusive lock on the file itself."""

    def __init__(self, path: Path):
        self.path = path
        self._fh = None

    def __enter__(self) -> dict:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        try:
            self._fh = open(self.path.with_suffix(".lock"), "a+")
            fcntl.flock(self._fh, fcntl.LOCK_EX)
        except OSError:
            self._fh = None
        self.data = _tidy(_load(self.path))
        return self.data

    def __exit__(self, *exc) -> None:
        try:
            if self.data.get("users") or self.data.get("resource_pid"):
                _save(self.path, self.data)
            else:
                self.path.unlink(missing_ok=True)
        finally:
            if self._fh is not None:
                try:
                    fcntl.flock(self._fh, fcntl.LOCK_UN)
                    self._fh.close()
                except OSError:
                    pass


def claim(name: str, resource_pid: int | None, mine: bool) -> dict:
    """Record that this process is using a resource, and whether it started it."""
    with _Locked(path_for(name)) as data:
        data["resource_pid"] = (
            int(resource_pid) if resource_pid else data["resource_pid"]
        )
        if mine:
            if data["started_by"] is None and not data["adopted"]:
                data["started_by"] = os.getpid()
        elif data["started_by"] is None:
            data["adopted"] = True
        if os.getpid() not in data["users"]:
            data["users"].append(os.getpid())
        return dict(data)


def join(name: str) -> dict | None:
    """Use a resource somebody else started."""
    p = path_for(name)
    if not p.exists():
        return None
    with _Locked(p) as data:
        if data["resource_pid"] is None:
            return None
        if os.getpid() not in data["users"]:
            data["users"].append(os.getpid())
        if data["started_by"] is None and not data["adopted"]:
            data["started_by"] = os.getpid()
        return dict(data)


def release(name: str) -> str:
    """Stop using it."""
    p = path_for(name)
    if not p.exists():
        return GONE
    with _Locked(p) as data:
        me = os.getpid()
        if me in data["users"]:
            data["users"].remove(me)
        if data["users"]:
            return STILL_IN_USE
        if data["adopted"]:
            # Leave the file: another process may still join it
            return ADOPTED
        if data["started_by"] in (me, None):
            data["resource_pid"] = None
            return STOP
        return STILL_IN_USE


def forget(name: str) -> None:
    """Drop the record entirely."""
    p = path_for(name)
    p.unlink(missing_ok=True)
    p.with_suffix(".lock").unlink(missing_ok=True)
    p.with_suffix(".tmp").unlink(missing_ok=True)


def owner(name: str) -> int | None:
    p = path_for(name)
    if not p.exists():
        return None
    return _tidy(_load(p))["started_by"]


def users(name: str) -> list[int]:
    p = path_for(name)
    if not p.exists():
        return []
    return _tidy(_load(p))["users"]


def resource_pid(name: str) -> int | None:
    p = path_for(name)
    if not p.exists():
        return None
    return _tidy(_load(p))["resource_pid"]


def running(name: str) -> bool:
    """Whether the resource itself is still alive, not whether we think so."""
    pid = resource_pid(name)
    return bool(pid and _alive(pid))


# -- test seams -------------------------------------------------------------
# Named for what they are.


def _set_owner_for_test(name: str, pid: int | None) -> None:
    p = path_for(name)
    data = _load(p)
    data["started_by"] = pid
    _save(p, data)


def _set_users_for_test(name: str, pids: list[int]) -> None:
    p = path_for(name)
    data = _load(p)
    data["users"] = list(pids)
    _save(p, data)


def _add_user_for_test(name: str, pid: int) -> None:
    p = path_for(name)
    data = _load(p)
    if pid not in data["users"]:
        data["users"].append(pid)
    _save(p, data)
