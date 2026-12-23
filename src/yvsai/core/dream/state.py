"""The files a dream pass keeps, and nothing else touches them."""

from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path

from yvsai import paths

# A day between automatic passes: the thing being consolidated is a day's work,
# and a pass whose result nobody reads cannot be corrected.
DUE_AFTER = 86400.0
RETRY_AFTER = 4 * 3600.0
DONE_DAYS = 30


def dream_dir(scope: str) -> Path:
    return paths.dream_dir(scope)


def load(scope: str) -> dict:
    try:
        raw = json.loads(paths.dream_file(scope).read_text())
    except Exception:  # noqa: BLE001
        return {}
    if not isinstance(raw, dict):
        return {}
    # The pre-two-stage marks are dropped on the way in, so no reader can
    # mistake them for these.
    raw.pop("sessions", None)
    return raw


def save(scope: str, state: dict) -> None:
    try:
        p = paths.dream_file(scope)
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_name(f"{p.name}.{os.getpid()}.tmp")
        tmp.write_text(json.dumps(state, indent=2))
        tmp.replace(p)
    except Exception:  # noqa: BLE001
        pass


def due(state: dict, now: float) -> bool:
    """Is an automatic pass owed?"""
    if not state.get("caught_up"):
        return False
    retry = float(state.get("retry_after") or 0.0)
    if retry and now < retry:
        return False
    last = float(state.get("last_run") or 0.0)
    if not last:
        return True
    if last > now:
        return False
    return (now - last) >= DUE_AFTER


# -- the inbox and the record --------------------------------------------


def _inbox_dir(scope: str) -> Path:
    return dream_dir(scope) / "inbox"


def _done_dir(scope: str) -> Path:
    return dream_dir(scope) / "done"


def _write(p: Path, record: dict) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(f".{p.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(record, indent=1, ensure_ascii=False))
    tmp.replace(p)


def write_inbox(scope: str, sid: int, frm: int, to: int, record: dict) -> Path:
    """One read's candidates, named for the session and the range it covers, so
    the file says what it is without being opened."""
    p = _inbox_dir(scope) / f"{int(sid)}-{int(frm)}-{int(to)}.json"
    _write(p, record)
    return p


def _episode_file(scope: str, sid: int) -> Path:
    return dream_dir(scope) / "episodes" / f"{int(sid)}.json"


def episodes(scope: str, sid: int) -> dict:
    """A conversation's episodes, one per part the reader read it in:
    `{"session", "title", "parts": [{"from", "to", "read_at", …}]}`, or `{}`.
    """
    try:
        return json.loads(_episode_file(scope, sid).read_text())
    except Exception:  # noqa: BLE001
        return {}


def write_episode(
    scope: str, sid: int, frm: int, to: int, episode: dict, title: str = ""
) -> None:
    rec = episodes(scope, sid) or {"session": int(sid), "parts": []}
    if title:
        rec["title"] = title
    kept = [
        p
        for p in rec.get("parts") or []
        if not (int(p.get("from", 0)) < to and int(p.get("to", 0)) > frm)
    ]
    part = {k: v for k, v in episode.items() if k != "session"}
    kept.append({"from": int(frm), "to": int(to), **part})
    rec["parts"] = sorted(kept, key=lambda p: int(p.get("from", 0)))
    _write(_episode_file(scope, sid), rec)


def inbox(scope: str) -> list[tuple[Path, dict]]:
    """A file that will not parse is left where it is and skipped: one bad file
    may not wedge the queue (the agent mailbox's rule)."""
    d = _inbox_dir(scope)
    if not d.is_dir():
        return []
    out = []
    for p in sorted(
        (f for f in d.iterdir() if f.suffix == ".json"),
        key=lambda f: (f.stat().st_mtime, f.name),
    ):
        try:
            out.append((p, json.loads(p.read_text())))
        except Exception:  # noqa: BLE001
            continue
    return out


def rewrite_inbox(path: Path, record: dict) -> None:
    """The same read with fewer candidates keeping its place in the queue."""
    mtime = path.stat().st_mtime
    _write(path, record)
    os.utime(path, (mtime, mtime))


def to_done(path: Path, record: dict) -> Path:
    dest = path.parent.parent / "done" / path.name
    if dest.exists():
        dest = dest.with_name(f"{dest.stem}.{int(time.time())}.json")
    _write(dest, record)
    path.unlink(missing_ok=True)
    return dest


def reoffer_unjudged(scope: str) -> int:
    """Put every read a judgement never came back for into the inbox again,
    strikes cleared."""
    d = _done_dir(scope)
    if not d.is_dir():
        return 0
    n = 0
    for f in sorted(d.iterdir()):
        if f.suffix != ".json":
            continue
        try:
            record = json.loads(f.read_text())
        except (OSError, ValueError):
            continue
        if not (isinstance(record, dict) and record.get("unjudged")):
            continue
        back = {
            k: v for k, v in record.items() if k not in ("unjudged", "strikes")
        }
        name = f.name.split(".", 1)[0] + ".json"
        _write(_inbox_dir(scope) / name, back)
        f.unlink(missing_ok=True)
        n += 1
    return n


UNWRITTEN_CHECKED = "unwritten_checked"
_RANGE = re.compile(r"^(\d+)-(\d+)-(\d+)(?:\.|$)")


def _written(scope: str) -> dict[int, list[tuple[int, int]]]:
    """Every range something was written for, by session: an episode's parts, a
    read waiting in the inbox, a record in `done/`."""
    out: dict[int, list[tuple[int, int]]] = {}
    for d in (_inbox_dir(scope), _done_dir(scope)):
        if not d.is_dir():
            continue
        for f in d.iterdir():
            m = _RANGE.match(f.name)
            if m and f.suffix == ".json":
                out.setdefault(int(m[1]), []).append((int(m[2]), int(m[3])))
    ep = dream_dir(scope) / "episodes"
    if ep.is_dir():
        for f in ep.glob("*.json"):
            if not f.stem.isdigit():
                continue
            for p in episodes(scope, int(f.stem)).get("parts") or []:
                out.setdefault(int(f.stem), []).append(
                    (int(p.get("from", 0) or 0), int(p.get("to", 0) or 0))
                )
    return out


def reoffer_unwritten(scope: str) -> int:
    """Move each read mark back to where the writing for its session stops,
    once per project."""
    st = load(scope)
    if st.get(UNWRITTEN_CHECKED):
        return 0
    written = _written(scope)
    marks = st.get("read") or {}
    moved = 0
    for key, mark in list(marks.items()):
        try:
            sid, mark = int(key), int(mark or 0)
        except (TypeError, ValueError):
            continue
        end = 0
        for frm, to in sorted(written.get(sid, [])):
            if frm > end:
                break
            end = max(end, to)
        if end >= mark:
            continue
        moved += 1
        if end:
            marks[key] = end
        else:
            marks.pop(key)
    st[UNWRITTEN_CHECKED] = True
    save(scope, st)
    return moved


def prune_done(scope: str, now: float) -> None:
    d = _done_dir(scope)
    if not d.is_dir():
        return
    cutoff = now - DONE_DAYS * 86400
    for f in d.iterdir():
        try:
            if f.stat().st_mtime < cutoff:
                f.unlink()
        except OSError:
            continue


# -- the lock ------------------------------------------------------------


def _lock_file(scope: str) -> Path:
    return dream_dir(scope) / "lock"


def _alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _read_lock(scope: str) -> dict | None:
    try:
        held = json.loads(_lock_file(scope).read_text())
    except Exception:  # noqa: BLE001
        return None
    return held if isinstance(held, dict) else None


def lock_holder(scope: str) -> dict | None:
    """Who is dreaming in this project, or None."""
    held = _read_lock(scope)
    if held is None or not _alive(int(held.get("pid") or 0)):
        return None
    return held


def take_lock(scope: str, name: str) -> bool:
    """One pass per project."""
    f = _lock_file(scope)
    f.parent.mkdir(parents=True, exist_ok=True)
    body = json.dumps(
        {"pid": os.getpid(), "name": name, "since": time.time(), "step": ""}
    )
    for _ in range(2):
        try:
            fd = os.open(f, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            if lock_holder(scope) is not None:
                return False
            f.unlink(missing_ok=True)
            continue
        with os.fdopen(fd, "w") as out:
            out.write(body)
        return True
    return False


def set_step(scope: str, step: str) -> None:
    """How far the pass has got, for every other terminal's bar."""
    held = _read_lock(scope)
    if held is None or int(held.get("pid") or 0) != os.getpid():
        return
    held["step"] = step
    try:
        _write(_lock_file(scope), held)
    except OSError:
        pass


def release_lock(scope: str) -> None:
    """Free the lock if it is this process's; another holder's is left."""
    held = _read_lock(scope)
    if held is not None and int(held.get("pid") or 0) == os.getpid():
        _lock_file(scope).unlink(missing_ok=True)
