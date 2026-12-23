"""Scheduled tasks on disk."""

from __future__ import annotations

import hashlib
import json
import os
import re
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime
from pathlib import Path

from yvsai import paths
from yvsai.core.cron.schedule import (
    CronError,
    next_fire,
    parse_schedule,
    resolve,
)

# A task the model created lasts a week unless you keep it. This bounds how
# long a forgotten job can run.
MODEL_TTL = 7 * 86400.0

MODES = ("manual", "yolo")
FENCES = ("off", "workspace", "readonly")
PROMPTS = ("full", "minimal")
DELIVER = ("session", "telegram", "file", "all")
DELIVER_DEFAULT = "all"

# Kebab-ish, and bounded. The name IS the directory, so this is the guard that
# stops a name from being a path.
_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}\Z")

# How much of runs.jsonl a reader will look at. A task firing every ten minutes
# writes ~4,300 lines a month and nothing here needs older than that.
_TAIL = 4000


@dataclass(frozen=True)
class Task:
    name: str
    schedule: str
    brief: str
    kind: str
    zone: str
    created_at: float
    created_by: str  # "user" | "model"
    digest: str
    enabled: bool = True
    expires_at: float | None = None
    mode: str = "yolo"
    sandbox: str = "workspace"
    prompt: str = "full"
    model: str | None = None
    catchup: bool = True
    deliver: str = DELIVER_DEFAULT
    on_change: bool = False
    max_wall: int = 1800
    # The session that last saved it
    session: str = ""
    coerced: tuple[str, ...] = field(default=(), compare=False)


def local_zone() -> str:
    """The machine's IANA zone name, or UTC."""
    from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

    tz = os.environ.get("TZ", "").strip()
    if tz:
        try:
            ZoneInfo(tz)
            return tz
        except (ZoneInfoNotFoundError, ValueError, KeyError):
            pass
    link = Path("/etc/localtime")
    try:
        if link.is_symlink():
            target = os.readlink(link)
            if "zoneinfo/" in target:
                name = target.split("zoneinfo/", 1)[1]
                ZoneInfo(name)
                return name
    except (OSError, ZoneInfoNotFoundError, ValueError, KeyError):
        pass
    return "UTC"


def is_task_name(name: str) -> bool:
    """Whether this could be a task's name."""
    said = name or ""
    return bool(_NAME.match(said)) and said.strip(".") != ""


def _check_name(name: str) -> str:
    said = (name or "").strip()
    if not _NAME.match(said) or said.strip(".") == "":
        raise CronError(
            f"not a task name: {name!r}. Letters, digits, dot, dash and "
            f"underscore; it is the directory the task lives in"
        )
    return said


def _one_of(value: str, allowed: tuple[str, ...], field: str) -> str:
    if value not in allowed:
        raise CronError(f"{field}: {value!r} is not one of {allowed}")
    return value


def digest(task: Task) -> str:
    """What this task WAS, when you last looked at it."""
    blob = "\n".join(
        [task.brief, task.schedule, task.mode, task.sandbox, task.prompt]
    )
    return "sha256:" + hashlib.sha256(blob.encode()).hexdigest()[:16]


def _write_atomic(path: Path, text: str) -> None:
    """Temp file in the same directory, then `os.replace`."""
    import threading

    path.parent.mkdir(parents=True, exist_ok=True)
    # The pid and the thread in the name: the clock's claim and the run it
    # spawned write `last.json` in the same instant
    tmp = path.with_name(
        f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp"
    )
    try:
        tmp.write_text(text)
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


_TRUE = frozenset({"true", "yes", "on", "1"})
_FALSE = frozenset({"false", "no", "off", "0", ""})


def _as_bool(v) -> bool:
    if isinstance(v, bool):
        return v
    if isinstance(v, int | float) and v in (0, 1):
        return bool(v)
    if isinstance(v, str) and v.strip().lower() in _TRUE:
        return True
    if isinstance(v, str) and v.strip().lower() in _FALSE:
        return False
    raise ValueError(v)


def _as_float(v) -> float | None:
    if v is None:
        return None
    if isinstance(v, bool):
        raise ValueError(v)
    if isinstance(v, int | float):
        return float(v)
    if isinstance(v, str):
        return float(v.strip())
    raise ValueError(v)


def _as_choice(v, allowed: tuple[str, ...]) -> str:
    said = str(v).strip().lower() if isinstance(v, str) else None
    if said in allowed:
        return said
    raise ValueError(v)


def _coerce(raw: dict) -> tuple[dict, list[str]] | None:
    """`task.json` as the types `Task` declares, and what had to change."""
    notes: list[str] = []
    out: dict = {}

    def put(key, value, *, said=True):
        if said and key in raw and raw[key] != value:
            notes.append(f"{key} {raw[key]!r} read as {value!r}")
        out[key] = value

    try:
        created_at = _as_float(raw.get("created_at"))
    except ValueError:
        return None
    if created_at is None:
        return None
    put("created_at", created_at, said=False)
    for key in ("schedule", "kind", "zone", "digest"):
        if key not in raw:
            return None
        v = raw[key]
        put(key, v if isinstance(v, str) else ("" if v is None else str(v)))
    try:
        by = _as_choice(raw.get("created_by"), ("user", "model"))
    except ValueError:
        by = "model"
    put("created_by", by)

    def choice(key, allowed, strict):
        if key not in raw:
            return
        try:
            put(key, _as_choice(raw[key], allowed))
        except ValueError:
            put(key, strict)

    choice("mode", MODES, "manual")
    choice("sandbox", FENCES, "readonly")
    choice("prompt", PROMPTS, "full")
    choice("deliver", DELIVER, DELIVER_DEFAULT)
    for key, strict in (
        ("enabled", False),
        ("catchup", False),
        ("on_change", False),
    ):
        if key in raw:
            try:
                put(key, _as_bool(raw[key]))
            except ValueError:
                put(key, strict)
    if "expires_at" in raw:
        try:
            put("expires_at", _as_float(raw["expires_at"]))
        except ValueError:
            put(
                "expires_at", created_at + MODEL_TTL if by == "model" else None
            )
    if "max_wall" in raw:
        try:
            wall = int(_as_float(raw["max_wall"]) or 0)
            if wall < 1:
                raise ValueError(wall)
            put("max_wall", wall)
        except ValueError:
            put("max_wall", 1800)
    if "session" in raw:
        v = raw["session"]
        put("session", v if isinstance(v, str) else "")
    if "model" in raw:
        m = raw["model"]
        put("model", m.strip() if isinstance(m, str) and m.strip() else None)
    return out, notes


def load(name: str) -> Task | None:
    """The task, or None."""
    said = _check_name(name)
    d = paths.cron_task_dir(said)
    try:
        raw = json.loads((d / "task.json").read_text())
        brief = (d / "brief.md").read_text()
    except (OSError, ValueError):
        return None
    if not isinstance(raw, dict):
        return None
    read = _coerce(raw)
    if read is None:
        return None
    fields, notes = read
    try:
        return Task(name=said, brief=brief, coerced=tuple(notes), **fields)
    except TypeError:
        return None


def unreadable() -> list[str]:
    """The folders under `cron/` that are not a task this can read."""
    out = []
    try:
        entries = sorted(paths.cron_dir().iterdir())
    except OSError:
        return []
    for d in entries:
        if not d.is_dir():
            continue
        if not _NAME.match(d.name) or d.name.strip(".") == "":
            out.append(d.name)
        elif load(d.name) is None:
            out.append(d.name)
    return out


def all_tasks() -> list[Task]:
    """Every task in this project, by name."""
    out = []
    try:
        entries = sorted(paths.cron_dir().iterdir())
    except OSError:
        return []
    for d in entries:
        if not d.is_dir():
            continue
        if not _NAME.match(d.name) or d.name.strip(".") == "":
            continue
        t = load(d.name)
        if t is not None:
            out.append(t)
    return out


def save(
    name: str,
    schedule: str,
    brief: str,
    *,
    by: str,
    now: float,
    zone: str | None = None,
    **kw,
) -> Task:
    """Create or edit."""
    said = _check_name(name)
    if by not in ("user", "model"):
        raise CronError(f"by: {by!r} is not 'user' or 'model'")
    zone = zone or local_zone()
    sched = parse_schedule(resolve(schedule, zone, now), zone)
    if sched.kind == "every" and sched.seconds < 60:
        raise CronError(
            f"{schedule!r} is under a minute — the clock checks once a "
            f"minute, so the shortest interval is `every 1m`"
        )

    existing = load(said)
    if (
        sched.when is not None
        and sched.when <= now
        and (existing is None or existing.schedule != sched.raw)
    ):
        # Only a schedule that is new or changed: a fired `at` task
        # keeps its past moment, and its brief must still be
        # correctable.
        raise CronError(
            f"{sched.raw!r} has already passed — it is "
            f"{local_time(now, zone)} in {zone}"
        )

    def _keep(field, default):
        """An omitted field keeps what the task already had."""
        if field in kw:
            return kw.pop(field)
        return getattr(existing, field) if existing else default

    mode = _one_of(_keep("mode", "yolo"), MODES, "mode")
    fence = _one_of(_keep("sandbox", "workspace"), FENCES, "sandbox")
    prompt = _one_of(_keep("prompt", "full"), PROMPTS, "prompt")
    deliver = _one_of(_keep("deliver", DELIVER_DEFAULT), DELIVER, "deliver")
    catchup = bool(_keep("catchup", True))
    on_change = bool(_keep("on_change", False))
    model = _keep("model", None)
    session = str(_keep("session", "") or "")
    kw.pop("max_rounds", None)
    max_wall = int(_keep("max_wall", 1800))
    if max_wall < 1:
        raise CronError(
            "max_wall must be positive — a cap of zero is a task "
            "that cannot run, which is what enabled is for"
        )
    if kw:
        raise CronError(f"unknown field(s): {sorted(kw)}")

    if existing is None:
        created_at, created_by = now, by
        expires_at = now + MODEL_TTL if by == "model" else None
    else:
        created_at, created_by = existing.created_at, existing.created_by
        if sched.kind == "once":
            created_at = now
        # Never extended here, by anyone. Editing is not keeping.
        expires_at = existing.expires_at

    enabled = bool(existing.enabled) if existing else True
    if (
        existing is not None
        and not existing.enabled
        and spent(existing, now)
        and next_fire(sched, now, created_at) is not None
    ):
        enabled = True
    task = Task(
        name=said,
        schedule=sched.raw,
        brief=brief,
        kind=sched.kind,
        zone=zone,
        created_at=created_at,
        created_by=created_by,
        digest="",
        enabled=enabled,
        expires_at=expires_at,
        mode=mode,
        sandbox=fence,
        prompt=prompt,
        model=model,
        catchup=catchup,
        deliver=deliver,
        on_change=on_change,
        max_wall=max_wall,
        session=session,
    )
    task = replace(task, digest=digest(task))

    d = paths.cron_task_dir(said)
    d.mkdir(parents=True, exist_ok=True)
    _write_atomic(d / "brief.md", brief)
    _write_atomic(d / "task.json", json.dumps(_body(task), indent=2) + "\n")
    return task


def _body(task: Task) -> dict:
    """What task.json holds: everything but the brief (its own file) and what
    `load()` noticed (a reading, not a setting)."""
    return {
        k: v for k, v in asdict(task).items() if k not in ("brief", "coerced")
    }


def update(name: str, **fields) -> Task:
    """Change one stored field."""
    t = load(name)
    if t is None:
        raise CronError(f"no task {name!r}")
    for k in fields:
        if k in ("brief", "schedule", "name", "created_at", "created_by"):
            raise CronError(f"{k} is not updatable — use save()")
    t = replace(t, coerced=(), **fields)
    _write_atomic(
        paths.cron_task_dir(t.name) / "task.json",
        json.dumps(_body(t), indent=2) + "\n",
    )
    return t


def put_back(name: str, before: Task | None) -> None:
    if before is None:
        remove(name, why="stopped")
        return
    d = paths.cron_task_dir(_check_name(name))
    _write_atomic(d / "brief.md", before.brief)
    _write_atomic(d / "task.json", json.dumps(_body(before), indent=2) + "\n")


def spent(task: Task, now: float) -> bool:
    """Whether a one-shot has nothing left ahead of it."""
    if task.kind != "once":
        return False
    try:
        s = parse_schedule(task.schedule, task.zone)
    except CronError:
        return False
    return next_fire(s, now, task.created_at) is None


def keep(name: str, now: float) -> Task:
    """ "This one is mine."""
    t = load(name)
    if t is None:
        raise CronError(f"no task {name!r}")
    return update(name, expires_at=None)


def arm_once(name: str) -> None:
    """Mark a task to run on its next start whatever `enabled` says."""
    d = paths.cron_task_dir(_check_name(name))
    d.mkdir(parents=True, exist_ok=True)
    (d / ".force").write_text(paths.current_session())


def forced_by(name: str) -> str:
    """The session that left the force marker, read before it is taken."""
    try:
        return (
            (paths.cron_task_dir(_check_name(name)) / ".force")
            .read_text()
            .strip()
        )
    except OSError:
        return ""


def take_force(name: str) -> bool:
    """Consumed, never reused."""
    path = paths.cron_task_dir(_check_name(name)) / ".force"
    try:
        path.unlink()
        return True
    except OSError:
        return False


def remove(name: str, why: str = "deleted") -> bool:
    """Delete the task and everything it recorded."""
    import shutil

    d = paths.cron_task_dir(_check_name(name))
    if not d.exists():
        return False
    said = ran(name)
    gone_row: dict = {"event": why, "ran": said}
    if why == "expired":
        import time as _time

        gone = load(name)
        row = {"at": _time.time(), "event": "expired", "ran": said}
        if gone is not None:
            row["brief"] = " ".join(gone.brief.split())[:200]
        if _tellable(gone, row):
            if key := _post_unheard(name, row, row["at"]):
                gone_row["unheard"] = key
    _remember(name, gone_row)
    bound = bound_timer(name)
    if bound:
        # Its timer goes with it. Left, it fired into nothing every
        # night, and the next task to take the name inherited an
        # approval given for this one.
        try:
            from yvsai.core.cron import export

            export.uninstall(name, bound)
        except Exception:  # noqa: BLE001
            pass
    shutil.rmtree(d, ignore_errors=True)
    return True


def _tellable(task: Task | None, row: dict) -> bool:
    """Whether a row is a run somebody is owed being told about."""
    event = row.get("event")
    if event == "concluded":
        told = bool(row.get("run"))
    elif event == "skipped":
        told = bool(row.get("alert"))
    else:
        told = event in ("dropped", "expired")
    if not told or task is None:
        return told
    if task.deliver == "file":
        return False
    result = str(row.get("result") or "changed")
    return not (task.on_change and event == "concluded" and result == "ok")


def _unheard_file(name: str, row: dict) -> Path:
    """One file per run, keyed on the task's own folder and the run, so two
    projects with a task of one name never share an entry."""
    if row.get("event") == "concluded" and row.get("run"):
        which = f"run:{row['run']}"
    else:
        which = f"{row.get('event')}:{row.get('at')}"
    where = str(paths.cron_task_dir(name))
    key = hashlib.sha256(f"{where}\0{which}".encode()).hexdigest()[:24]
    return paths.cron_unheard_dir() / f"{key}.json"


# A key as `_unheard_file` makes one. Read off a row on disk before it is
# joined to a path, so a hand-edited row cannot rename anything else.
_KEY = re.compile(r"[0-9a-f]{24}")


def _post_unheard(name: str, row: dict, now: float) -> str | None:
    """Put a run on the global queue; its key, or None if it could not be
    written."""
    entry = {
        "scope": paths.current_scope(),
        "folder": str(row.get("cwd") or os.getcwd()),
        "task": name,
        "row": row,
        "posted": float(now),
    }
    try:
        path = _unheard_file(name, row)
        path.parent.mkdir(parents=True, exist_ok=True)
        _write_atomic(path, json.dumps(entry) + "\n")
    except OSError:
        return None
    return path.stem


# A `.taken-<pid>` file is a claim whose taker died between the rename and the
# unlink.
_TAKEN_STALE = 3600.0


def unheard() -> list[dict]:
    """Every run not yet told, oldest first, claimed by nobody."""
    import time as _time

    d = paths.cron_unheard_dir()
    out = []
    try:
        files = list(d.iterdir())
    except OSError:
        return []
    for f in files:
        if ".taken-" in f.name:
            try:
                if _time.time() - f.stat().st_mtime > _TAKEN_STALE:
                    f.unlink()
            except OSError:
                pass
            continue
        if f.suffix != ".json" or not _KEY.fullmatch(f.stem):
            continue
        try:
            e = json.loads(f.read_text())
        except (OSError, ValueError):
            continue
        if not isinstance(e, dict) or not isinstance(e.get("row"), dict):
            continue
        if is_task_name(str(e.get("task", ""))):
            e["_file"] = str(f)
            out.append(e)
    out.sort(key=lambda e: _float(e.get("posted")))
    return out


def _float(v) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        return 0.0


def claim_unheard(entry: dict) -> dict | None:
    """Take one entry, or None if another terminal took it first."""
    src = Path(str(entry.get("_file") or ""))
    if src.parent != paths.cron_unheard_dir() or not _KEY.fullmatch(src.stem):
        return None
    mine = src.with_name(f"{src.stem}.taken-{os.getpid()}")
    try:
        os.rename(src, mine)
    except OSError:
        return None
    try:
        got = json.loads(mine.read_text())
    except (OSError, ValueError):
        got = None
    try:
        mine.unlink()
    except OSError:
        pass
    return got if isinstance(got, dict) else None


def claim_run(row: dict) -> bool:
    """Whether the terminal holding this row should tell it now."""
    key = str(row.get("unheard") or "")
    if not key:
        return True
    if not _KEY.fullmatch(key):
        return False
    path = paths.cron_unheard_dir() / f"{key}.json"
    return claim_unheard({"_file": str(path)}) is not None


def timer_file(name: str) -> Path:
    return paths.cron_task_dir(_check_name(name)) / "timer.json"


def bind_timer(name: str, kind: str, files: list[str]) -> None:
    """Record that an OS timer was installed for this task as it stands."""
    task = load(name)
    if task is None:
        raise CronError(f"no task {name!r}")
    _write_atomic(
        timer_file(name),
        json.dumps(
            {"digest": digest(task), "kind": kind, "files": list(files)},
            indent=2,
        )
        + "\n",
    )


def bound_timer(name: str) -> dict:
    """What `bind_timer` recorded, or {} for a task with no timer."""
    try:
        row = json.loads(timer_file(name).read_text())
    except (OSError, ValueError):
        return {}
    return row if isinstance(row, dict) else {}


def ran(name: str) -> str:
    for row in runs(name, 200):
        if row.get("event") == "concluded":
            t = load(name)
            when = local_time(
                float(row.get("at") or 0), t.zone if t else "UTC"
            )
            return f"it last ran {when} ({row.get('result', 'unknown')})"
    return "it never ran"


def sweep_expired(now: float) -> list[str]:
    """Remove every task past its expiry, and name them so the caller can say
    so."""
    gone = []
    for t in all_tasks():
        if t.expires_at is not None and t.expires_at <= now:
            if remove(t.name, why="expired"):
                gone.append(t.name)
    return gone


def history_file() -> Path:
    """Beside the task directories, so no removal of a task reaches it; a file,
    so `all_tasks()` never reads it as one."""
    return paths.cron_dir() / "history.jsonl"


# Past this, the history keeps its newer half. A conclusion is one short line;
# an every-ten-minutes task writes about 4,300 a month.
_HISTORY_MAX = 2_000_000


def _remember(name: str, event: dict, now: float | None = None) -> None:
    import time as _time

    row = {"at": float(_time.time() if now is None else now), "task": name}
    row.update(event)
    path = history_file()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a") as fh:
            fh.write(json.dumps(row) + "\n")
        if path.stat().st_size > _HISTORY_MAX:
            lines = path.read_text().splitlines()
            _write_atomic(path, "\n".join(lines[len(lines) // 2 :]) + "\n")
    except OSError:
        pass  # a record about a record never stops the run it describes


def history(name: str | None = None, limit: int = 50) -> list[dict]:
    """What the history holds for one task (or every task), newest first."""
    try:
        lines = history_file().read_text().splitlines()
    except OSError:
        return []
    out = []
    for line in reversed(lines):
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict) and (name is None or row.get("task") == name):
            out.append(row)
            if len(out) >= limit:
                break
    return out


def record(name: str, event: dict, now: float) -> dict:
    """Append one line to `runs.jsonl` and rewrite `last.json`."""
    d = paths.cron_task_dir(_check_name(name))
    d.mkdir(parents=True, exist_ok=True)
    row = {"at": float(now), **event}
    if _tellable(load(name), row):
        if key := _post_unheard(name, row, now):
            row["unheard"] = key
    runs_file = d / "runs.jsonl"
    with runs_file.open("a") as fh:
        fh.write(json.dumps(row) + "\n")
    try:
        if runs_file.stat().st_size > _RUNS_MAX:
            keep = _tail(runs_file, _RUNS_MAX // 2)
            _write_atomic(runs_file, keep)
    except OSError:
        pass
    _write_atomic(d / "last.json", json.dumps(row, indent=2) + "\n")
    if event.get("event") in ("concluded", "dropped"):
        _remember(
            name,
            {
                k: (str(v)[:300] if k == "summary" else v)
                for k, v in event.items()
                if k
                in (
                    "event",
                    "run",
                    "result",
                    "summary",
                    "error",
                    "log",
                    "count",
                    "reason",
                )
            },
            now,
        )
    return row


# How much of runs.jsonl a read looks at, from its end, and the size past which
# a write keeps the newer half.
_TAIL_BYTES = 512 * 1024
_RUNS_MAX = 4 * 1024 * 1024


def _tail(path: Path, size: int) -> str:
    """The last `size` bytes of a file, from the first whole line in them."""
    with path.open("rb") as fh:
        fh.seek(0, os.SEEK_END)
        end = fh.tell()
        start = max(0, end - size)
        fh.seek(start)
        data = fh.read()
    if start:
        cut = data.find(b"\n")
        data = data[cut + 1 :] if cut >= 0 else b""
    return data.decode("utf-8", "replace")


def runs(name: str, limit: int = 50) -> list[dict]:
    """The most recent entries, newest first."""
    path = paths.cron_task_dir(_check_name(name)) / "runs.jsonl"
    try:
        lines = _tail(path, _TAIL_BYTES).splitlines()[-_TAIL:]
    except OSError:
        return []
    out = []
    for line in reversed(lines):
        line = line.strip()
        if not line:
            continue
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict):
            out.append(row)
        if len(out) >= limit:
            break
    return out


def last(name: str) -> dict:
    """The last recorded event, or `{}`."""
    path = paths.cron_task_dir(_check_name(name)) / "last.json"
    try:
        row = json.loads(path.read_text())
    except (OSError, ValueError):
        return {}
    return row if isinstance(row, dict) else {}


def run_log(name: str, run_id: str) -> Path:
    """Where one run's transcript goes."""
    d = paths.cron_task_dir(_check_name(name)) / "runs"
    d.mkdir(parents=True, exist_ok=True)
    return d / f"{re.sub(r'[^A-Za-z0-9_-]', '', run_id)}.log"


def local_time(ts: float, zone: str) -> str:
    """A fire time as a user reads it."""
    from zoneinfo import ZoneInfo

    try:
        tz = ZoneInfo(zone)
    except Exception:  # noqa: BLE001
        tz = None
    return datetime.fromtimestamp(ts, tz).strftime("%Y-%m-%d %H:%M")


__all__ = [
    "CronError",
    "DELIVER",
    "DELIVER_DEFAULT",
    "FENCES",
    "MODEL_TTL",
    "MODES",
    "PROMPTS",
    "Task",
    "all_tasks",
    "bind_timer",
    "bound_timer",
    "arm_once",
    "digest",
    "forced_by",
    "history",
    "history_file",
    "keep",
    "put_back",
    "unheard",
    "claim_unheard",
    "claim_run",
    "spent",
    "last",
    "load",
    "local_time",
    "local_zone",
    "ran",
    "record",
    "remove",
    "timer_file",
    "run_log",
    "runs",
    "save",
    "sweep_expired",
    "is_task_name",
    "take_force",
    "unreadable",
    "update",
]
