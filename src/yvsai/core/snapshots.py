"""What a file held before a tool wrote to it, so a rewind can put it back."""

from __future__ import annotations

import hashlib
import json
import shutil
from dataclasses import dataclass
from pathlib import Path

from yvsai import paths

# 4 MiB. Big enough for any source file anybody edits by hand, small enough
# that a hundred points of them is not a surprise on the disk.
MAX_BLOB = 4 * 1024 * 1024

KEEP_POINTS = 100

# Where in the conversation we are: (session id, point). Set by the app at the
# top of a turn. None means "not in a session", and nothing is recorded.
_where: tuple[int | None, int] = (None, 0)


@dataclass
class Result:
    """What a restore actually did."""

    restored: int = 0
    deleted: int = 0
    skipped: int = 0


def at(session_id: int | None, point: int) -> None:
    """Say where in the conversation the next writes belong."""
    global _where
    _where = (session_id, int(point or 0))


def session_dir(session_id: int) -> Path:
    return paths.checkpoints_dir() / str(session_id)


def _journal(session_id: int) -> Path:
    return session_dir(session_id) / "journal.jsonl"


def _blobs(session_id: int) -> Path:
    return session_dir(session_id) / "blobs"


def blob_count(session_id: int) -> int:
    try:
        return sum(1 for _ in _blobs(session_id).iterdir())
    except OSError:
        return 0


def _rows(session_id: int) -> list[dict]:
    """Every row, in the order written."""
    out: list[dict] = []
    try:
        text = _journal(session_id).read_text(errors="replace")
    except OSError:
        return out
    for line in text.splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict) and "path" in row:
            out.append(row)
    return out


def before_write(path) -> None:
    """Keep what `path` holds now, if this point has not kept it already."""
    session_id, point = _where
    if session_id is None:
        return
    try:
        p = Path(path).expanduser()
        key = str(p)
        for row in _rows(session_id):
            if row.get("path") == key and int(row.get("point", 0)) >= point:
                return  # already have this point's state
        existed = p.is_file()
        blob = ""
        oversize = False
        if existed:
            data = p.read_bytes()
            if len(data) > MAX_BLOB:
                oversize = True
            else:
                blob = hashlib.sha256(data).hexdigest()
                d = _blobs(session_id)
                d.mkdir(parents=True, exist_ok=True)
                dest = d / blob
                if not dest.exists():
                    tmp = dest.with_suffix(".tmp")
                    tmp.write_bytes(data)
                    tmp.replace(dest)
        elif p.exists():
            return  # a directory, or something that is not a file
        _append(
            session_id,
            {
                "point": point,
                "path": key,
                "blob": blob,
                "existed": existed,
                "oversize": oversize,
            },
        )
    except OSError:
        return


def _append(session_id: int, row: dict) -> None:
    j = _journal(session_id)
    j.parent.mkdir(parents=True, exist_ok=True)
    with open(j, "a", encoding="utf-8") as f:
        f.write(json.dumps(row) + "\n")


def _plan(session_id: int, point: int) -> dict[str, dict]:
    """Path -> the earliest row at or after `point`."""
    out: dict[str, dict] = {}
    for row in _rows(session_id):
        if int(row.get("point", 0)) < point:
            continue
        out.setdefault(str(row.get("path", "")), row)
    out.pop("", None)
    return out


def has_changes(session_id: int, point: int) -> bool:
    """Whether rewinding to `point` would put any file back."""
    return bool(_plan(session_id, point))


def written_since(session_id: int, points: list[int]) -> dict[int, int]:
    """For each point, how many files rewinding to it would put back."""
    latest: dict[str, int] = {}
    for row in _rows(session_id):
        key = str(row.get("path", ""))
        if not key:
            continue
        n = int(row.get("point", 0))
        if n > latest.get(key, -1):
            latest[key] = n
    marks = list(latest.values())
    return {p: sum(1 for m in marks if m >= p) for p in points}


def restore(session_id: int, point: int) -> Result:
    r = Result()
    for key, row in _plan(session_id, point).items():
        p = Path(key)
        try:
            # A symlink or a hard link writes somewhere other than
            # where it appears to. Skipped and counted, never
            # silently rewritten.
            if p.is_symlink() or (p.is_file() and p.stat().st_nlink > 1):
                r.skipped += 1
                continue
            if not row.get("existed"):
                if p.exists():
                    p.unlink()
                    r.deleted += 1
                continue
            if row.get("oversize") or not row.get("blob"):
                r.skipped += 1
                continue
            src = _blobs(session_id) / str(row["blob"])
            if not src.is_file():
                r.skipped += 1
                continue
            p.parent.mkdir(parents=True, exist_ok=True)
            tmp = p.with_suffix(p.suffix + ".tmp")
            tmp.write_bytes(src.read_bytes())
            tmp.replace(p)
            r.restored += 1
        except OSError:
            r.skipped += 1
    drop_from(session_id, point)
    return r


def drop_from(session_id: int, point: int) -> None:
    """Forget every row at or after `point`, and the blobs left unreferenced."""
    rows = _rows(session_id)
    live = [row for row in rows if int(row.get("point", 0)) < point]
    if len(live) == len(rows):
        return
    j = _journal(session_id)
    try:
        tmp = j.with_suffix(".tmp")
        tmp.write_text("".join(json.dumps(row) + "\n" for row in live))
        tmp.replace(j)
        wanted = {str(row.get("blob")) for row in live if row.get("blob")}
        for f in _blobs(session_id).iterdir():
            if f.name not in wanted:
                f.unlink(missing_ok=True)
    except OSError:
        pass


def prune(session_id: int, keep: int = KEEP_POINTS) -> None:
    """Drop points older than the last `keep`, and blobs nothing references."""
    rows = _rows(session_id)
    if not rows:
        return
    points = sorted({int(r.get("point", 0)) for r in rows})
    if len(points) <= keep:
        return
    floor = points[-keep]
    live = [r for r in rows if int(r.get("point", 0)) >= floor]
    j = _journal(session_id)
    tmp = j.with_suffix(".tmp")
    tmp.write_text("".join(json.dumps(r) + "\n" for r in live))
    tmp.replace(j)
    wanted = {str(r.get("blob")) for r in live if r.get("blob")}
    try:
        for f in _blobs(session_id).iterdir():
            if f.name not in wanted:
                f.unlink(missing_ok=True)
    except OSError:
        pass


def forget(session_id: int) -> None:
    """Everything for one session."""
    shutil.rmtree(session_dir(session_id), ignore_errors=True)


def sweep(keep_sessions: set[int] | None = None) -> None:
    """Drop stores for sessions that are gone."""
    if keep_sessions is None:
        return
    try:
        for d in paths.checkpoints_dir().iterdir():
            if not d.is_dir():
                continue
            try:
                sid = int(d.name)
            except ValueError:
                continue
            if sid not in keep_sessions:
                shutil.rmtree(d, ignore_errors=True)
    except OSError:
        pass


def size_bytes(session_id: int) -> int:
    total = 0
    try:
        for f in _blobs(session_id).iterdir():
            total += f.stat().st_size
    except OSError:
        return 0
    return total


__all__ = [
    "MAX_BLOB",
    "KEEP_POINTS",
    "Result",
    "at",
    "before_write",
    "blob_count",
    "drop_from",
    "forget",
    "has_changes",
    "prune",
    "restore",
    "session_dir",
    "size_bytes",
    "sweep",
    "written_since",
]


def undo_last(session_id: int) -> tuple[str, str]:
    rows = _rows(session_id)
    if not rows:
        return "", "nothing"
    row = rows[-1]
    p = Path(str(row.get("path", "")))
    what = "skipped"
    try:
        if p.is_symlink() or (p.is_file() and p.stat().st_nlink > 1):
            what = "skipped"
        elif not row.get("existed"):
            if p.exists():
                p.unlink()
            what = "removed"
        elif row.get("oversize") or not row.get("blob"):
            what = "skipped"
        else:
            src = _blobs(session_id) / str(row["blob"])
            if src.is_file():
                p.parent.mkdir(parents=True, exist_ok=True)
                tmp = p.with_suffix(p.suffix + ".tmp")
                tmp.write_bytes(src.read_bytes())
                tmp.replace(p)
                what = "restored"
    except OSError:
        what = "skipped"
    live = rows[:-1]
    j = _journal(session_id)
    try:
        tmp = j.with_suffix(".tmp")
        tmp.write_text("".join(json.dumps(r) + "\n" for r in live))
        tmp.replace(j)
        wanted = {str(r.get("blob")) for r in live if r.get("blob")}
        for f in _blobs(session_id).iterdir():
            if f.name not in wanted:
                f.unlink(missing_ok=True)
    except OSError:
        pass
    return str(p), what


def changes(session_id: int) -> list[tuple[str, bytes | None, bool]]:
    """Every path this session wrote, with its earliest kept state."""
    out = []
    for key, row in _plan(session_id, 0).items():
        if not row.get("existed"):
            out.append((key, None, True))
            continue
        if row.get("oversize") or not row.get("blob"):
            out.append((key, None, False))
            continue
        src = _blobs(session_id) / str(row["blob"])
        try:
            out.append((key, src.read_bytes(), True))
        except OSError:
            out.append((key, None, False))
    return out
