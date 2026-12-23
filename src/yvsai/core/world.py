"""`_stale_reads` already names the files the model HAS READ that changed."""

from __future__ import annotations

import os
import time
import zlib
from dataclasses import dataclass, field
from pathlib import Path
from yvsai.core import provenance

# Directories a user never means when they ask what changed.
SKIP_DIRS = frozenset(
    {
        "node_modules",
        "__pycache__",
        "venv",
        "dist",
        "build",
        "target",
        "vendor",
    }
)

# Past this the walk is abandoned. 20,000 is comfortably above this repo's
# 12,141 and below the size at which a walk stops fitting inside a wake.
MAX_FILES = 20_000

# Every path is named, and each one says what happened to it. A count is not
# actionable. They are three different decisions.
LIST_CEILING = 200

# A baseline nobody has come back for. One file per session and no other
# cleanup exists, so a SIGKILLed session would otherwise leave one for ever.
PRUNE_AFTER = 7 * 86400.0


@dataclass
class Change:
    added: list[str] = field(default_factory=list)
    removed: list[str] = field(default_factory=list)
    modified: list[str] = field(default_factory=list)

    def __bool__(self) -> bool:
        return bool(self.added or self.removed or self.modified)

    def all(self) -> list[str]:
        return sorted({*self.added, *self.removed, *self.modified})


def humanize(seconds: float) -> str:
    """A gap, as a user would say it."""
    secs = max(0, int(seconds))
    if secs < 60:
        return f"{secs}s"
    if secs < 3600:
        return f"{secs // 60}m"
    hours, mins = secs // 3600, (secs % 3600) // 60
    return f"{hours}h {mins:02d}m" if mins else f"{hours}h"


def snapshot(root, cap: int = MAX_FILES) -> dict[str, int] | None:
    """`{relative path: mtime_ns}` for the tree, or None past `cap`."""
    root = Path(root)
    out: dict[str, int] = {}
    for base, dirs, files in os.walk(root, topdown=True):
        dirs[:] = [
            d for d in dirs if d not in SKIP_DIRS and not d.startswith(".")
        ]
        for f in files:
            p = os.path.join(base, f)
            try:
                out[os.path.relpath(p, root)] = os.stat(p).st_mtime_ns
            except OSError:
                continue
            if len(out) > cap:
                return None
    return out


def changed(before, after) -> Change:
    """What moved between two snapshots."""
    if not before or after is None:
        return Change()
    out = Change()
    for path, stamp in after.items():
        was = before.get(path)
        if was is None:
            out.added.append(path)
        elif was != stamp:
            out.modified.append(path)
    out.removed = [p for p in before if p not in after]
    for lst in (out.added, out.removed, out.modified):
        lst.sort()
    return out


def head(root) -> str:
    """The checked-out branch, a short sha when detached, "" for neither."""
    try:
        text = (Path(root) / ".git" / "HEAD").read_text().strip()
    except OSError:
        return ""
    if text.startswith("ref:"):
        return text.split("/")[-1]
    return text[:8] if text else ""


def status_head(root, limit: int = 8, timeout: float = 2.0) -> list[str]:
    """The first `limit` lines of `git status --porcelain`, or []."""
    import subprocess

    r = Path(root)
    if not (r / ".git").exists():
        return []
    try:
        out = subprocess.run(
            ["git", "status", "--porcelain", "--untracked-files=normal"],
            cwd=str(r),
            capture_output=True,
            text=True,
            timeout=timeout,
            stdin=subprocess.DEVNULL,
        )
    except (OSError, subprocess.SubprocessError):
        return []
    if out.returncode != 0:
        return []
    lines = [ln.rstrip() for ln in out.stdout.splitlines() if ln.strip()]
    if len(lines) > limit:
        return lines[:limit] + [f"…and {len(lines) - limit} more"]
    return lines


def note(change: Change, idle: float, branch: str, was: str) -> str:
    """The harness note, or "" when nothing moved."""
    from yvsai.ui.render import esc

    moved = branch and was and branch != was
    if not change and not moved:
        return ""
    lines = [
        provenance.system_note(
            f"[System: the world moved while you were idle for "
            f"{humanize(idle)} — this was not you.]",
            kind="world",
        )
    ]
    if moved:
        lines.append(f"- branch {esc(was)} → {esc(branch)}")
    groups = (
        ("edited", change.modified),
        ("added", change.added),
        ("deleted", change.removed),
    )
    total = sum(len(p) for _v, p in groups)
    if total > LIST_CEILING:
        counts = ", ".join(f"{len(p)} {v}" for v, p in groups if p)
        lines.append(
            f"- {counts} — too many to list; `git status` for the detail"
        )
    else:
        for verb, paths in groups:
            for path in paths:
                # One line per file, and the verb on every one
                # of them.
                lines.append(f"- {verb}: {esc(path)}")
    lines.append(
        "- re-read anything you are about to edit; what you had is stale."
    )
    return "\n".join(lines)


# ------------------------------------------------------- where it is kept


def _dir(root) -> Path:
    from yvsai import paths

    return paths.cache_dir() / "world" / paths._safe_scope(str(root))


def _file(root, session: str) -> Path:
    from yvsai import paths

    return _dir(root) / f"{paths._safe_scope(session) or 'anon'}.snap"


def save(root, session: str, snap) -> None:
    """Write the baseline, compressed, and prune anything abandoned."""
    if snap is None:
        return
    try:
        d = _dir(root)
        d.mkdir(parents=True, exist_ok=True)
        blob = "\n".join(f"{m}\t{p}" for p, m in sorted(snap.items()))
        tmp = _file(root, session).with_suffix(".tmp")
        tmp.write_bytes(zlib.compress(blob.encode(), 6))
        tmp.replace(_file(root, session))
        cutoff = time.time() - PRUNE_AFTER
        for old in d.glob("*.snap"):
            try:
                if old.stat().st_mtime < cutoff:
                    old.unlink()
            except OSError:
                pass
    except Exception:  # noqa: BLE001
        pass


def load(root, session: str) -> dict[str, int] | None:
    """The stored baseline, or None when there is none or it is unreadable."""
    try:
        raw = zlib.decompress(_file(root, session).read_bytes()).decode()
    except Exception:  # noqa: BLE001
        return None
    out: dict[str, int] = {}
    for line in raw.split("\n"):
        stamp, _, path = line.partition("\t")
        if path:
            try:
                out[path] = int(stamp)
            except ValueError:
                continue
    return out or None


def adopt(root, session: str) -> dict[str, int] | None:
    """A baseline left by a session that is no longer running."""
    from yvsai.core import roster

    try:
        live = {r.uuid for r in roster.live(str(root)) if r.uuid}
    except Exception:  # noqa: BLE001
        live = set()
    live.add(session)
    best, when = None, -1.0
    try:
        files = list(_dir(root).glob("*.snap"))
    except OSError:
        return None
    for f in files:
        if f.stem in live:
            continue
        try:
            ts = f.stat().st_mtime
        except OSError:
            continue
        if ts > when:
            best, when = f, ts
    return load(root, best.stem) if best is not None else None


def forget(root, session: str) -> None:
    """Drop this session's baseline."""
    try:
        _file(root, session).unlink(missing_ok=True)
    except OSError:
        pass
