"""The side column's Files section: every file the agent tree wrote through a
file tool, newest first, with how many lines it gained and lost since.
"""

from __future__ import annotations

import difflib
import hashlib
import json
import os
import threading
import time
from dataclasses import dataclass
from pathlib import Path

MAX_BLOB = 4 * 1024 * 1024

_lock = threading.Lock()
# path -> ((mtime_ns, size), (adds, dels, state))
_cache: dict[str, tuple[tuple[int, int], tuple]] = {}


@dataclass
class FileChange:
    path: str
    by: str
    t: float
    adds: int | None
    dels: int | None
    # "" an ordinary change, "new" made this session, "deleted" gone since,
    # "large" past the copy's cap, "binary" not text.
    state: str


def _dir() -> Path:
    from yvsai import paths

    return paths.session_baselines_dir()


def _who() -> str:
    try:
        from yvsai.core import identity

        return identity.whoami()
    except Exception:  # noqa: BLE001
        return ""


def _key(path: Path) -> str:
    return hashlib.sha256(str(path).encode()).hexdigest()[:20]


def remember(path: str) -> None:
    """Keep what `path` holds now, if nobody in this session has yet."""
    try:
        p = Path(path).expanduser()
        try:
            p = p.resolve()
        except OSError:
            pass
        d = _dir()
        k = _key(p)
        meta = d / f"{k}.json"
        if meta.exists():
            return
        d.mkdir(parents=True, exist_ok=True, mode=0o700)
        existed = p.is_file()
        if not existed and p.exists():
            return  # a folder, or something that is not a file
        large = False
        data = b""
        if existed:
            size = p.stat().st_size
            if size > MAX_BLOB:
                large = True
            else:
                data = p.read_bytes()
        try:
            fd = os.open(meta, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            return
        if existed and not large:
            (d / f"{k}.blob").write_bytes(data)
        with os.fdopen(fd, "w") as f:
            json.dump(
                {
                    "path": str(p),
                    "existed": existed,
                    "large": large,
                    "by": _who(),
                    "t": time.time(),
                },
                f,
            )
    except Exception:  # noqa: BLE001
        return


def _count(old: list[str], new: list[str]) -> tuple[int, int]:
    adds = dels = 0
    sm = difflib.SequenceMatcher(None, old, new, autojunk=False)
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag in ("replace", "delete"):
            dels += i2 - i1
        if tag in ("replace", "insert"):
            adds += j2 - j1
    return adds, dels


def _lines(data: bytes) -> list[str] | None:
    if b"\x00" in data:
        return None
    return data.decode("utf-8", "replace").splitlines()


def _measure(
    d: Path, k: str, meta: dict
) -> tuple[int | None, int | None, str]:
    p = Path(meta["path"])
    try:
        st = p.stat()
    except OSError:
        return None, None, "deleted"
    stamp = (st.st_mtime_ns, st.st_size)
    with _lock:
        hit = _cache.get(meta["path"])
    if hit is not None and hit[0] == stamp:
        return hit[1]
    if meta.get("large") or st.st_size > MAX_BLOB:
        got = (None, None, "large")
    else:
        old_b = (d / f"{k}.blob").read_bytes() if meta.get("existed") else b""
        new_b = p.read_bytes()
        old, new = _lines(old_b), _lines(new_b)
        if old is None or new is None:
            got = (None, None, "binary")
        else:
            a, x = _count(old, new)
            got = (a, x, "" if meta.get("existed") else "new")
    with _lock:
        _cache[meta["path"]] = (stamp, got)
    return got


def changes(limit: int = 8) -> tuple[list[FileChange], int, int, int]:
    """The files written this session, newest first (at most `limit`), and over
    all of them: how many, lines added, lines removed."""
    out: list[FileChange] = []
    try:
        d = _dir()
        metas = sorted(d.glob("*.json"))
    except Exception:  # noqa: BLE001
        return [], 0, 0, 0
    for m in metas:
        try:
            meta = json.loads(m.read_text())
            adds, dels, state = _measure(d, m.stem, meta)
        except Exception:  # noqa: BLE001
            continue
        if state == "" and not adds and not dels:
            continue
        p = Path(meta["path"])
        try:
            t = p.stat().st_mtime
        except OSError:
            t = float(meta.get("t") or 0.0)
        out.append(
            FileChange(str(p), str(meta.get("by") or ""), t, adds, dels, state)
        )
    out.sort(key=lambda c: -c.t)
    adds = sum(c.adds or 0 for c in out)
    dels = sum(c.dels or 0 for c in out)
    return out[: max(0, limit)], len(out), adds, dels


def diff_lines(path: str, limit: int = 2000) -> list[str]:
    """A file's bytes are anyone's, so every control character is shown as
    notation, never sent."""
    try:
        p = Path(path).expanduser()
        try:
            p = p.resolve()
        except OSError:
            pass
        d = _dir()
        k = _key(p)
        meta_f = d / f"{k}.json"
        if not meta_f.exists():
            return ["(this conversation has not written it)"]
        meta = json.loads(meta_f.read_text())
        if meta.get("large"):
            return ["(too large to have kept a copy of)"]
        old_b = (d / f"{k}.blob").read_bytes() if meta.get("existed") else b""
        try:
            new_b = p.read_bytes() if p.stat().st_size <= MAX_BLOB else None
        except OSError:
            new_b = b""
        if new_b is None:
            return ["(too large to diff)"]
        old, new = _lines(old_b), _lines(new_b)
        if old is None or new is None:
            return ["(not text)"]
        rows = list(
            difflib.unified_diff(old, new, "before", "now", lineterm="", n=2)
        )
    except Exception as e:  # noqa: BLE001
        return [f"(could not read: {type(e).__name__})"]
    out = [_shown(r) for r in rows[:limit]]
    if len(rows) > limit:
        out.append(f"… {len(rows) - limit} more lines")
    return out or ["(no change)"]


def _shown(line: str) -> str:
    out = []
    for ch in line:
        o = ord(ch)
        if ch == "\t":
            out.append("    ")
        elif o < 32 or o == 127 or 0x80 <= o < 0xA0:
            out.append(f"^{chr(o + 64)}" if o < 32 else f"<U+{o:04X}>")
        else:
            out.append(ch)
    return "".join(out)
