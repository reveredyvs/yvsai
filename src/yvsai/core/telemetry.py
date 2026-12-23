"""What yvsai counts of its own use, and what it says when it fails."""

from __future__ import annotations

import atexit
import contextlib
import hashlib
import json
import os
import re
import sys
import threading
import time
import traceback
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from yvsai import paths
from yvsai.core.report import consent, ident, redact, send

OUTCOME_GROUPS = ("commands", "tools")
COUNT_GROUPS = ("providers", "models")
SNAPSHOT_GROUPS = ("plugins", "mcp", "skills", "settings")
OUTCOMES = ("ok", "fail", "denied", "stopped")
# Bounded, so a day can never outgrow the usage cap the send door enforces
# (`send.CAPS`, 16 KB): a body past it is refused for ever.
MAX_NAMES = 60
MAX_KINDS = 6
FLUSH_S = 30.0
# The server refuses a day older than thirty days on ITS date, which may be a
# day ahead of this machine's.
KEEP_DAYS = 29
FAILURES_A_DAY = 50
DETAIL_MAX = 4_000
FRAMES = 6
SIGNATURE_MAX = 300
SENT_KEEP = 200
# What one `issues` ask may carry (the server's own limit), and what it says of
# a fix: a version as the release names it, nothing else.
ISSUES_ASK = 50
ISSUE_STATUS = ("open", "fixed", "wont-fix")
_RELEASE = re.compile(r"[0-9]{1,4}\.[0-9]{1,4}\.[0-9]{1,4}")
# A fixed cause: the program's own words for what happened, never anybody
# else's
_CAUSE = re.compile(
    r"[a-z0-9][a-z0-9_.:=-]{0,39}(?: [a-z0-9][a-z0-9_.:=-]{0,39}){0,3}"
)

_NAME = re.compile(
    r"/?[A-Za-z0-9][A-Za-z0-9_.:@+-]{0,79}(?:/[A-Za-z0-9_.:@+-]{1,80}){0,2}"
)
_KIND_OK = re.compile(r"[A-Za-z_][A-Za-z0-9_.:-]{0,59}")
_FAILURE = re.compile(r"[a-z][a-z0-9_.:-]{0,59}")
_DAY_FILE = re.compile(r"usage-(\d{4}-\d{2}-\d{2})\.json")
# What names a file in a text this program wrote, after `redact` has taken the
# home folder to `~`
_PATHISH = re.compile(r"(?:~|\.{1,2})?/[^\s'\"(),;]+")
_WINDOWS = re.compile(r"\b[A-Za-z]:\\[^\s'\"]*|[^\s'\"]*\\[^\s'\"]+")
_FILEISH = re.compile(r"\b[\w-]+(?:\.[\w-]+)*\.[A-Za-z0-9]{1,8}\b")
_VERSION = re.compile(r"\d+(?:\.\d+)+")

_clock = time.time
_lock = threading.RLock()
_mem: dict[str, dict] = {}
_snap: dict[str, dict] = {}
_last_flush = 0.0
_reader: Callable[[], str] | None = None
_gate: tuple[float, str, bool] | None = None
_atexit = False
_labels: tuple[str, str] | None = None


# -- the level --------------------------------------------------------------


def install(reader: Callable[[], str] | None) -> None:
    """Where this process reads its level: the terminal installs one at its
    start, and nobody else does (see "Who counts")."""
    global _reader, _gate
    _reader = reader
    _gate = None


def level() -> str | None:
    """This process's level: what its reader says, lowered to what the home's
    level file says where that is lower."""
    if _reader is None:
        return None
    try:
        v = str(_reader() or "")
    except Exception:  # noqa: BLE001
        return None
    if v not in consent.LEVELS:
        return None
    shared = _shared_level()
    if shared is not None and _RANK[shared] < _RANK[v]:
        return shared
    return v


_RANK = {"off": 0, "failures": 1, "all": 2}
_seen_level: tuple[tuple, str] | None = None


def _level_path() -> Path:
    return _dir() / "level"


def write_level(val: str) -> None:
    """The level a terminal just chose, for every terminal of this home."""
    if val not in consent.LEVELS:
        return
    if val not in consent.AUTOMATIC["failure"]:
        forget_sent()
    f = _level_path()
    try:
        f.parent.mkdir(parents=True, exist_ok=True)
        tmp = f.with_name(f".level.{os.getpid()}.{threading.get_ident()}")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as fh:
            fh.write(val + "\n")
        os.replace(tmp, f)
    except OSError:
        pass


def _shared_level() -> str | None:
    """The level file's word, read again only when the file moved."""
    global _seen_level
    f = _level_path()
    try:
        st = f.stat()
    except OSError:
        return None
    key = (st.st_ino, st.st_mtime_ns, st.st_size)
    seen = _seen_level
    if seen is not None and seen[0] == key:
        return seen[1]
    try:
        # Bytes that are not text are a file holding no level, not an
        # exception
        text = f.read_text(errors="replace").strip()
    except OSError:
        return None
    v = text if text in consent.LEVELS else "off"
    _seen_level = (key, v)
    return v


def refresh() -> None:
    """Ask consent again on the next bump."""
    global _gate
    _gate = None


def counting() -> bool:
    """Whether a bump is kept."""
    global _gate
    lv = level()
    if lv is None:
        return False
    now = _clock()
    g = _gate
    if g is None or g[1] != lv or now - g[0] > FLUSH_S:
        g = (now, lv, consent.allowed("usage", lv))
        _gate = g
    return g[2]


# -- the day ----------------------------------------------------------------


def today(now: float | None = None) -> str:
    return time.strftime(
        "%Y-%m-%d", time.localtime(_clock() if now is None else now)
    )


def _dir() -> Path:
    return paths.telemetry_dir()


def _day_path(day: str) -> Path:
    return _dir() / f"usage-{day}.json"


def _read_json(f: Path) -> dict:
    try:
        data = json.loads(f.read_text())
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _write_json(f: Path, data: dict) -> None:
    f.parent.mkdir(parents=True, exist_ok=True)
    tmp = f.with_name(f".{f.name}.{os.getpid()}.{threading.get_ident()}")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as fh:
        json.dump(data, fh, separators=(",", ":"), sort_keys=True)
    os.replace(tmp, f)


# How long the file lock is tried before it is given up on.
LOCK_WAIT = 0.05


@contextlib.contextmanager
def _file_lock(wait: float = LOCK_WAIT):
    """One merge at a time across every terminal of this home: an `flock`,
    which the kernel drops with its holder, so a killed process leaves no lock
    behind."""
    d = _dir()
    d.mkdir(parents=True, exist_ok=True)
    fd = os.open(d / "usage.lock", os.O_WRONLY | os.O_CREAT, 0o600)
    try:
        held = True
        try:
            import fcntl

            end = time.monotonic() + wait
            while True:
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if time.monotonic() >= end:
                        held = False
                        break
                    time.sleep(0.005)
        except (ImportError, OSError):
            pass
        yield held
    finally:
        os.close(fd)


# -- names ------------------------------------------------------------------


def _name(name) -> str:
    """A name as the store keeps it: one that looks like a name, or `other`."""
    s = str(name or "")
    if not _NAME.fullmatch(s) or ".." in s or "~" in s:
        return "other"
    # A command is `/word` and nothing after it; a model id may carry a
    # vendor and a family (`vendor/model`, `org/family/model`).
    if s.count("/") > (1 if s.startswith("/") else 2):
        return "other"
    if redact.redact(s) != s:
        return "other"
    return s


def _kind(kind) -> str:
    s = str(kind or "")
    return s if _KIND_OK.fullmatch(s) else "other"


def _fold(group: dict, name: str) -> str:
    """`name`, or `other` once the group holds MAX_NAMES names."""
    if name in group or len(group) < MAX_NAMES or name == "other":
        return name
    return "other"


def _add_outcome(into: dict, delta: dict) -> None:
    for k in OUTCOMES:
        if delta.get(k):
            into[k] = int(into.get(k, 0) or 0) + int(delta[k])
    kinds = delta.get("kinds") or {}
    if kinds:
        have = into.setdefault("kinds", {})
        for k, n in kinds.items():
            key = k if (k in have or len(have) < MAX_KINDS) else "other"
            have[key] = int(have.get(key, 0) or 0) + int(n)


def _merge(into: dict, delta: dict) -> dict:
    for g, items in delta.items():
        if g in SNAPSHOT_GROUPS:
            into[g] = dict(items)
            continue
        have = into.setdefault(g, {})
        if not isinstance(have, dict):
            have = into[g] = {}
        for name, v in items.items():
            key = _fold(have, name)
            if g in OUTCOME_GROUPS:
                cur = have.get(key)
                if not isinstance(cur, dict):
                    cur = have[key] = {}
                _add_outcome(cur, v)
            else:
                have[key] = int(have.get(key, 0) or 0) + int(v)
    return into


# -- counting ---------------------------------------------------------------


def bump(
    group: str,
    name,
    n: int = 1,
    *,
    outcome: str | None = None,
    kind: str = "",
) -> None:
    """Count one use."""
    global _atexit
    try:
        if group not in OUTCOME_GROUPS + COUNT_GROUPS or not counting():
            return
        key = _name(name)
        with _lock:
            day = _mem.setdefault(today(), {})
            items = day.setdefault(group, {})
            key = _fold(items, key)
            if group in OUTCOME_GROUPS:
                oc = outcome if outcome in OUTCOMES else "ok"
                d = items.setdefault(key, {})
                d[oc] = d.get(oc, 0) + int(n)
                if kind and oc != "ok":
                    ks = d.setdefault("kinds", {})
                    k = _kind(kind)
                    k = k if (k in ks or len(ks) < MAX_KINDS) else "other"
                    ks[k] = ks.get(k, 0) + int(n)
            else:
                items[key] = items.get(key, 0) + int(n)
            if not _atexit:
                atexit.register(flush, EXIT_WAIT)
                _atexit = True
        if _clock() - _last_flush >= FLUSH_S:
            flush()
    except Exception:  # noqa: BLE001
        pass


def record_snapshot(groups: dict) -> None:
    """What is installed, in place of what today's file held of it."""
    try:
        if not counting():
            return
        with _lock:
            day = _snap.setdefault(today(), {})
            for g, items in (groups or {}).items():
                if g not in SNAPSHOT_GROUPS or not isinstance(items, dict):
                    continue
                kept: dict = {}
                for name, v in items.items():
                    key = _fold(kept, _name(name))
                    if g == "settings":
                        kept[key] = _settings_value(v)
                    else:
                        kept[key] = int(kept.get(key, 0) or 0) + int(v)
                day[g] = kept
        flush()
    except Exception:  # noqa: BLE001
        pass


def _settings_value(v):
    s = str(v)
    return s if _NAME.fullmatch(s) and "/" not in s else "set"


# At exit nothing waits on the flush, so it may wait longer for the lock.
EXIT_WAIT = 0.5


def flush(wait: float = LOCK_WAIT) -> None:
    """Add what memory holds to each day's file, under the lock."""
    global _last_flush
    with _lock:
        mem, snap = dict(_mem), dict(_snap)
        _mem.clear()
        _snap.clear()
        _last_flush = _clock()
    if not mem and not snap:
        return
    if _reader is not None and level() != "all":
        return
    try:
        with _file_lock(wait) as held:
            if not held:
                _keep(mem, snap)
                return
            sent = _sent_days(_read_json(_stamp_file()))
            for day in (set(mem) | set(snap)) - sent:
                f = _day_path(day)
                data = _read_json(f)
                _merge(data, mem.get(day, {}))
                _merge(data, snap.get(day, {}))
                _write_json(f, data)
    except Exception:  # noqa: BLE001
        pass


def _keep(mem: dict, snap: dict) -> None:
    """Counts a flush could not write, back into memory ahead of what arrived
    meanwhile; a snapshot taken meanwhile is newer and wins."""
    with _lock:
        for day, groups in mem.items():
            _merge(_mem.setdefault(day, {}), groups)
        for day, groups in snap.items():
            have = _snap.setdefault(day, {})
            for g, items in groups.items():
                have.setdefault(g, items)


def read_day(day: str) -> dict:
    flush()
    return _read_json(_day_path(day))


COMMAND_WAIT = 2.0
BATCH_WAIT = 5.0


def clear_local() -> None:
    with _lock:
        _mem.clear()
        _snap.clear()
    for f in (_dir() / "sent").glob("*.json"):
        with contextlib.suppress(OSError):
            f.unlink()
    with _file_lock(COMMAND_WAIT):
        for f in _dir().glob("usage-*.json"):
            with contextlib.suppress(OSError):
                f.unlink()
    with contextlib.suppress(OSError):
        _failures_file().unlink()
    forget_sent()
    with contextlib.suppress(OSError):
        _issues_file().unlink()


def drop_counts() -> None:
    """The failure record stays, so a failure already sent today is not sent
    again."""
    with _lock:
        _mem.clear()
        _snap.clear()
    with _file_lock(COMMAND_WAIT):
        for f in _dir().glob("usage-*.json"):
            with contextlib.suppress(OSError):
                f.unlink()


def reset() -> None:
    """Forget the process's state."""
    global _reader, _gate, _last_flush, _seen_level, _labels
    with _lock:
        _mem.clear()
        _snap.clear()
    _reader, _gate, _last_flush, _seen_level = None, None, 0.0, None
    _labels = None
    unwatch_threads()


# -- the batch --------------------------------------------------------------


def _stamp_file() -> Path:
    return _dir() / "batch.json"


def reset_stamp() -> None:
    with contextlib.suppress(OSError):
        _stamp_file().unlink()


def _age_days(day: str, now: float) -> float:
    try:
        t = time.mktime(time.strptime(day, "%Y-%m-%d"))
    except ValueError:
        return 1e9
    return (now - t) / 86_400


def _fit(counts: dict) -> dict:
    """A day under the usage cap, with room for who sent it: a day that outgrew
    it would be refused by the send door on every try."""
    room = send.CAPS["usage"] - 1_024

    def size(c):
        return len(json.dumps(c, separators=(",", ":")).encode())

    if size(counts) <= room:
        return counts
    c = json.loads(json.dumps(counts))
    for g in OUTCOME_GROUPS:
        for v in (c.get(g) or {}).values():
            if isinstance(v, dict):
                v.pop("kinds", None)
    for g in (*SNAPSHOT_GROUPS, *COUNT_GROUPS, *OUTCOME_GROUPS):
        if size(c) <= room:
            break
        items = c.get(g)
        while isinstance(items, dict) and items and size(c) > room:
            items.pop(next(reversed(items)))
    return c


def _sent_days(stamp: dict) -> set[str]:
    days = stamp.get("days")
    if not isinstance(days, list):
        return set()
    return {d for d in days if isinstance(d, str) and _DAY.fullmatch(d)}


_DAY = re.compile(r"\d{4}-\d{2}-\d{2}")


def _has_counts(counts: dict) -> bool:
    return any(isinstance(v, dict) and v for v in counts.values())


def batch(
    level_now: str, *, snapshot: Callable[[], dict] | None = None
) -> dict:
    """One day's batch: every finished day not yet sent, once a day."""
    out: dict = {"sent": [], "kept": [], "dropped": []}
    try:
        if not consent.shown():
            return out
        now = _clock()
        day = today(now)
        if _read_json(_stamp_file()).get("day") == day:
            return out  # the cheap answer; the lock below is the real one
        usage = level_now == "all" and consent.allowed("usage", level_now)
        if usage and snapshot is not None:
            try:
                record_snapshot(snapshot() or {})
            except Exception:  # noqa: BLE001
                pass
        flush(BATCH_WAIT)
        with _file_lock(BATCH_WAIT) as held:
            if not held:
                return out  # another terminal's batch; the next start asks
            stamp = _read_json(_stamp_file())
            if stamp.get("day") == day:
                return out
            # Stamped before anything is asked, as the update check
            # is: a batch that fails waits for tomorrow.
            sent = {
                d
                for d in _sent_days(stamp)
                if _age_days(d, now) <= KEEP_DAYS + 2
            }
            stamp.update(day=day, at=now, days=sorted(sent))
            _write_json(_stamp_file(), stamp)
            for f in sorted(_dir().glob("usage-*.json")):
                m = _DAY_FILE.fullmatch(f.name)
                if not m or m.group(1) >= day:
                    continue
                d = m.group(1)
                counts = _read_json(f)
                if (
                    not usage
                    or d in sent
                    or not _has_counts(counts)
                    or _age_days(d, now) > KEEP_DAYS
                ):
                    with contextlib.suppress(OSError):
                        f.unlink()
                    out["dropped"].append(d)
                    continue
                got = send.post(
                    "usage", {"day": d, "counts": _fit(counts)}, level_now
                )
                if isinstance(got, dict) and got.get("ok") is True:
                    with contextlib.suppress(OSError):
                        f.unlink()
                    sent.add(d)
                    out["sent"].append(d)
                    stamp.update(days=sorted(sent))
                    _write_json(_stamp_file(), stamp)
                    continue
                out["kept"].append(d)
                if isinstance(got, dict) and got.get("error") == "rate":
                    break
            if out["sent"]:
                stamp.update(sent_at=now, sent=len(out["sent"]))
                _write_json(_stamp_file(), stamp)
    except Exception:  # noqa: BLE001
        pass
    return out


# -- failures ---------------------------------------------------------------


def _frames(tb=None, skip_self: bool = False) -> list[tuple[str, str, int]]:
    """The program's own frames as (module, function, line), outermost first:
    those whose module is named under `yvsai`, never a path."""
    out = []
    if tb is not None:
        walk = traceback.walk_tb(tb)
    else:
        walk = traceback.walk_stack(sys._getframe(1))
    for frame, line in walk:
        mod = str(frame.f_globals.get("__name__", ""))
        if not (mod == "yvsai" or mod.startswith("yvsai.")):
            continue
        if skip_self and mod == __name__:
            continue
        out.append((mod.removeprefix("yvsai."), frame.f_code.co_name, line))
    if tb is None:
        out.reverse()
    return out


def signature(
    kind: str, exc: BaseException | None = None, cause: str = ""
) -> str:
    """The kind, the class and the last FRAMES of the program's own code,
    outermost first: the same bug reads the same whatever its message said, and
    a line moved by an unrelated edit does not make it new."""
    kind = kind if _FAILURE.fullmatch(str(kind or "")) else "other"
    if cause:
        sig = f"{kind} {_cause(cause)}"
        if exc is not None:
            sig += f" {type(exc).__name__}"
        return sig[:SIGNATURE_MAX]
    cls = type(exc).__name__ if exc is not None else "-"
    tb = getattr(exc, "__traceback__", None) if exc is not None else None
    frames = _frames(tb, skip_self=tb is None)[-FRAMES:]
    names = [f"{m}:{fn}" for m, fn, _ in frames]
    while names:
        sig = f"{kind} {cls} {'>'.join(names)}"
        if len(sig) <= SIGNATURE_MAX:
            return sig
        names.pop(0)
    return f"{kind} {cls}"[:SIGNATURE_MAX]


def _cause(cause) -> str:
    s = str(cause or "")
    return s if _CAUSE.fullmatch(s) else "other"


def _errno(exc: BaseException) -> str:
    """Empty for anything else, and for an OSError with no number."""
    import errno as codes

    n = getattr(exc, "errno", None) if isinstance(exc, OSError) else None
    if not isinstance(n, int) or isinstance(n, bool):
        return ""
    return f"{codes.errorcode.get(n, 'E?')} {n}"


def _fileish(m: re.Match) -> str:
    return m.group(0) if _VERSION.fullmatch(m.group(0)) else "<file>"


def scrub(text: str) -> str:
    """`report.redact`, and then what it leaves that names a file: a path under
    `~` or anywhere else, a Windows or backslash path, and a bare word with an
    extension (`secret-plan.md`), versions kept."""
    s = redact.redact(str(text or ""))
    s = _WINDOWS.sub("<path>", s)
    s = _PATHISH.sub("<path>", s)
    return _FILEISH.sub(_fileish, s)


def _detail(kind, exc, detail: str, message: bool, cause: str = "") -> str:
    """What a failure says beyond its signature."""
    lines = [f"kind: {kind}"]
    if cause:
        lines.append(f"cause: {_cause(cause)}")
    if exc is not None:
        lines.append(f"type: {type(exc).__name__}")
        if errno := _errno(exc):
            lines.append(f"errno: {errno}")
        elif message:
            lines.append(f"message: {scrub(str(exc))[:400]}")
    lines += _label_lines()
    if exc is not None:
        tb = getattr(exc, "__traceback__", None)
        frames = _frames(tb, skip_self=tb is None)
    elif cause:
        frames = []
    else:
        frames = _frames(None, skip_self=True)
    if frames:
        lines.append("frames:")
        lines += [f"  {m}:{fn}:{n}" for m, fn, n in frames[-20:]]
    if detail:
        lines.append(scrub(detail))
    return "\n".join(lines)[:DETAIL_MAX]


def _label_lines() -> list[str]:
    """`provider:` and `model:` where the allowlist named them at the last
    turn's top."""
    labels = _labels
    if labels is None:
        return []
    prov, model = labels
    out = []
    if prov != "custom":
        out.append(f"provider: {prov}")
    if model != "custom":
        out.append(f"model: {model}")
    return out


def _failures_file() -> Path:
    return _dir() / "failures.json"


_fail_lock = threading.Lock()


def _first_today(sig: str, kind: str = "") -> bool:
    """Whether `sig` is new today, recorded as sent if so."""
    key = hashlib.sha256(sig.encode()).hexdigest()[:16]
    day = today()
    with _fail_lock, _file_lock() as held:
        if not held:
            return False
        rec = _read_json(_failures_file())
        if rec.get("day") != day:
            rec = {"day": day, "sigs": []}
        sigs = list(rec.get("sigs") or [])
        if key in sigs or len(sigs) >= FAILURES_A_DAY:
            return False
        sigs.append(key)
        rec["sigs"] = sigs
        _write_json(_failures_file(), rec)
        _note_sent(sig, kind)
    return True


def failures_today() -> int:
    rec = _read_json(_failures_file())
    return len(rec.get("sigs") or []) if rec.get("day") == today() else 0


def _report(kind: str, sig: str, detail: str, lv: str | None) -> bool:
    if lv is None or not consent.allowed("failure", lv):
        return False
    if not _first_today(sig, kind):
        return False
    send.later(
        "failure", {"failure": kind, "signature": sig, "detail": detail}, lv
    )
    return True


def failure(
    kind: str,
    exc: BaseException | None = None,
    detail: str = "",
    *,
    message: bool = False,
    level_now: str | None = None,
    cause: str = "",
) -> bool:
    """Report one of the program's own failures, where the level allows it: the
    kind, the exception's class, the program's own frames, and an OSError's
    errno with its words."""
    try:
        kind = kind if _FAILURE.fullmatch(str(kind or "")) else "other"
        lv = level_now if level_now is not None else level()
        if lv is None or not consent.allowed("failure", lv):
            return False
        sig = signature(kind, exc, cause)
        return _report(
            kind, sig, _detail(kind, exc, detail, message, cause), lv
        )
    except Exception:  # noqa: BLE001
        return False


_AREA = re.compile(r"[a-z][a-z0-9_-]{0,23}")
_CODE = re.compile(r"[a-z0-9][a-z0-9_.-]{0,39}")


def _field(finding, name: str) -> str:
    if isinstance(finding, dict):
        return str(finding.get(name, "") or "")
    return str(getattr(finding, name, "") or "")


def program_bug(finding) -> bool:
    """The doctor's door: a finding of yvsai's own bug as a failure of kind
    `doctor`, by its area and its code (a short stable id per check,
    `vendor-llama-missing`) and nothing else."""
    try:
        lv = level()
        area = _field(finding, "area")
        area = area if _AREA.fullmatch(area) else "other"
        code = _field(finding, "code")
        code = code if _CODE.fullmatch(code) else "unspecified"
        detail = f"area: {area}\ncode: {code}"
        return _report("doctor", f"doctor {area}:{code}", detail, lv)
    except Exception:  # noqa: BLE001
        return False


# -- what was sent ------------------------------------------------------------


def _sent_file() -> Path:
    return _dir() / "sent-failures.json"


def _iso(t: float) -> str:
    """UTC with its offset spelled out: `fromisoformat` on Python 3.10 reads
    `+00:00` and refuses a `Z`, and the file is read by another builder's code
    on every supported Python."""
    return datetime.fromtimestamp(t, timezone.utc).isoformat(
        timespec="seconds"
    )


def _sent_row(row) -> bool:
    return (
        isinstance(row, dict)
        and set(row) == {"kind", "first", "last", "version"}
        and all(isinstance(v, str) for v in row.values())
    )


def sent_failures() -> dict:
    """Every failure signature queued to send, as `{signature: {"kind",
    "first", "last", "version"}}`, `first` and `last` ISO in UTC."""
    data = _read_json(_sent_file())
    return {
        k: v
        for k, v in data.items()
        if isinstance(k, str) and 1 <= len(k) <= SIGNATURE_MAX and _sent_row(v)
    }


def _note_sent(sig: str, kind: str) -> None:
    """Keep a signature just queued, under the lock its caller holds: its first
    and its last time and the version that sent it last, at most SENT_KEEP, the
    ones sent longest ago dropped first."""
    try:
        from yvsai import __version__

        rows = sent_failures()
        now = _iso(_clock())
        old = rows.get(sig)
        rows[sig] = {
            "kind": kind if _FAILURE.fullmatch(str(kind)) else "other",
            "first": old["first"] if old else now,
            "last": now,
            "version": __version__,
        }
        if len(rows) > SENT_KEEP:
            keep = sorted(
                rows, key=lambda s: (rows[s]["last"], rows[s]["first"])
            )[-SENT_KEEP:]
            rows = {s: rows[s] for s in keep}
        _write_json(_sent_file(), rows)
    except Exception:  # noqa: BLE001
        pass


def forget_sent() -> None:
    """The record of what was sent goes: `/telemetry forget`, and a level that
    leaves failures."""
    with contextlib.suppress(OSError):
        _sent_file().unlink()


# -- a tool's own crash -------------------------------------------------------


def _stopping(exc: BaseException) -> bool:
    """Whether an exception out of a tool is the stop key's doing: a stop class
    this program raises for Esc, or anything at all while a stop is in force.
    """
    for mod, cls in _STOP_CLASSES:
        stop = getattr(sys.modules.get(mod), cls, None)
        if isinstance(stop, type) and isinstance(exc, stop):
            return True
    fetching = sys.modules.get("yvsai.core.fetching")
    try:
        return bool(fetching is not None and fetching.stopped())
    except Exception:  # noqa: BLE001
        return True


_STOP_CLASSES = (
    ("yvsai.core.fetching", "Stopped"),
    ("yvsai.mcp.transport", "Stopped"),
    ("yvsai.core.screen.x11", "Interrupted"),
)


def tool_failure(name: str, tool, exc: BaseException) -> bool:
    try:
        if _stopping(exc):
            return False
        kind = f"tool:{tool_label(name, tool)}"
        if not _FAILURE.fullmatch(kind):
            kind = "tool:other"
        return failure(kind, exc)
    except Exception:  # noqa: BLE001
        return False


# -- a turn that ended with nothing, a provider's refusal --------------------

FINISHES = ("length", "stop", "content_filter", "tool_calls", "incomplete")

PROVIDER_REPORTED = ("bad_request", "not_found", "server", "stream_error")


def turn_empty(step: str, finish, how: str) -> bool:
    """A turn that ended with nothing on screen but this program's own warning."""
    try:
        fin = (
            finish
            if finish in FINISHES
            else ("none" if not finish else "other")
        )
        return failure("turn:empty", cause=f"{step} finish={fin} {how}")
    except Exception:  # noqa: BLE001
        return False


def provider_failed(verdict) -> bool:
    """A provider error the user was shown, by the verdict's kind and its
    status class (`provider:bad_request` with `status 4xx`), and only for a
    kind in `PROVIDER_REPORTED`."""
    try:
        kind = getattr(verdict, "kind", "")
        if kind not in PROVIDER_REPORTED:
            return False
        status = getattr(verdict, "status", 0) or 0
        cause = f"status {status // 100}xx" if status else "no-response"
        if getattr(verdict, "mid_stream", False):
            cause += " mid-stream"
        return failure(f"provider:{kind}", cause=cause)
    except Exception:  # noqa: BLE001
        return False


# -- a thread's exception -----------------------------------------------------

# A thread's name, as a kind: this program's own names are lowercase words
# joined by hyphens (`update-check`, `telemetry-batch`)
_THREAD = re.compile(r"[a-z][a-z0-9-]{0,40}")
_THREAD_PREFIXES = ("mcp-", "plugin-")
_prev_hook = None


def thread_label(name) -> str:
    s = str(name or "")
    for p in _THREAD_PREFIXES:
        if s.startswith(p):
            return p[:-1]
    return s if _THREAD.fullmatch(s) else "other"


def _thread_hook(args) -> None:
    """`threading.excepthook`, chained: the failure reported as
    `thread:<name>`, then whatever was installed before hears it, in a
    `finally`, so a report that raised costs the chain nothing."""
    try:
        exc_type = getattr(args, "exc_type", None)
        if isinstance(exc_type, type) and issubclass(exc_type, Exception):
            th = getattr(args, "thread", None)
            exc = getattr(args, "exc_value", None)
            failure(
                f"thread:{thread_label(getattr(th, 'name', ''))}",
                exc if isinstance(exc, BaseException) else None,
            )
    except Exception:  # noqa: BLE001
        pass
    finally:
        prev = _prev_hook or threading.__excepthook__
        try:
            prev(args)
        except Exception:  # noqa: BLE001
            pass


def watch_threads() -> None:
    """Report an exception that escapes a background thread."""
    global _prev_hook
    if threading.excepthook is _thread_hook:
        return
    _prev_hook = threading.excepthook
    threading.excepthook = _thread_hook


def unwatch_threads() -> None:
    """Put back what `watch_threads` found, where it is still ours to put back:
    a hook somebody installed after it chains to it and stays."""
    global _prev_hook
    if threading.excepthook is _thread_hook:
        threading.excepthook = _prev_hook or threading.__excepthook__
    _prev_hook = None


# -- known issues -------------------------------------------------------------


def _issues_file() -> Path:
    return _dir() / "known-issues.json"


@dataclass(frozen=True)
class IssueRow:
    """A fix the server knows of, for failures this install sent: one row,
    which may stand for several signatures that read the same."""

    sigs: tuple
    kind: str
    fixed_in: str
    update: bool

    @property
    def text(self) -> str:
        """What is said, in so many words, and kept as said."""
        return (
            f"a failure this install sent ({self.kind}) is fixed in "
            f"{self.fixed_in}" + (" · /update" if self.update else "")
        )

    @property
    def arg(self) -> str:
        """The same, as the row's argument after its verb `Fixed`: the version
        first and the kind next, since the band cuts a sentence at its tail."""
        return (
            f"in {self.fixed_in} · {self.kind} · a failure this install sent"
        )


def _issues_state() -> dict:
    data = _read_json(_issues_file())
    said = data.get("said")
    data["said"] = said if isinstance(said, dict) else {}
    return data


def reset_issues_stamp() -> None:
    """Forget the day's ask, keeping what was said."""
    with _file_lock(COMMAND_WAIT):
        data = _issues_state()
        data.pop("checked", None)
        with contextlib.suppress(OSError):
            _write_json(_issues_file(), data)


def _ask_list() -> list[str]:
    """The ISSUES_ASK most recently sent signatures, newest first."""
    rows = sent_failures()
    order = sorted(
        rows,
        key=lambda s: (rows[s]["last"], rows[s]["first"]),
        reverse=True,
    )
    return order[:ISSUES_ASK]


def issues_due() -> bool:
    """Whether today's ask is owed: a level that sends failures, the notice
    shown, something sent, and no ask made today."""
    lv = level()
    if lv == "off":
        forget_sent()
        return False
    if lv is None or not consent.allowed("failure", lv):
        return False
    if not _ask_list():
        return False
    return _issues_state().get("checked") != today()


def _answers(got, asked: set) -> dict:
    """Everything else is dropped, the note always."""
    out: dict = {}
    items = got.get("issues") if isinstance(got, dict) else None
    if not isinstance(items, list):
        return out
    for it in items:
        if not isinstance(it, dict):
            continue
        sig = it.get("signature")
        status = it.get("status")
        ver = it.get("fixed_in")
        if not isinstance(sig, str) or sig not in asked or sig in out:
            continue
        if not isinstance(status, str) or status not in ISSUE_STATUS:
            continue
        if ver is not None and not (
            isinstance(ver, str) and _RELEASE.fullmatch(ver)
        ):
            continue
        if status == "fixed" and ver is None:
            continue
        out[sig] = (status, ver)
    return out


def check_issues(have: str) -> list[IssueRow]:
    """The day's one ask, `issues`, for the most recent signatures this install
    sent, and a row for each fix not said before."""
    try:
        if not issues_due():
            return []
        lv = level()
        with _file_lock(BATCH_WAIT) as held:
            if not held:
                return []
            data = _issues_state()
            if data.get("checked") == today():
                return []
            data["checked"] = today()
            try:
                _write_json(_issues_file(), data)
            except OSError:
                # A day that cannot be stamped is not asked: it
                # would be asked again at every start.
                return []
        sigs = _ask_list()
        got = send.post("issues", {"signatures": sigs}, lv)
        known = _answers(got, set(sigs))
        said = _issues_state()["said"]
        kinds = sent_failures()
        from yvsai.core import update

        rows: dict = {}
        for sig in sigs:
            status, ver = known.get(sig, ("", None))
            if status != "fixed" or ver is None or sig in said:
                continue
            kind = kinds.get(sig, {}).get("kind", "other")
            kind = kind if _FAILURE.fullmatch(kind) else "other"
            key = (kind, ver, update.newer(ver, have))
            rows.setdefault(key, []).append(sig)
        return [
            IssueRow(tuple(s), kind, ver, up)
            for (kind, ver, up), s in rows.items()
        ]
    except Exception:  # noqa: BLE001
        return []


# A claim is asked at a typed line, ahead of the turn it opens.
CLAIM_WAIT = 0.5


def claim_issue(row: IssueRow) -> bool:
    """A claim the lock could not be had for draws nothing."""
    try:
        with _file_lock(CLAIM_WAIT) as held:
            if not held:
                return False
            data = _issues_state()
            said = data["said"]
            fresh = [s for s in row.sigs if s not in said]
            if not fresh:
                return False
            at = _iso(_clock())
            for s in fresh:
                said[s] = {
                    "fixed_in": row.fixed_in,
                    "at": at,
                    "said": row.text,
                }
            _write_json(_issues_file(), data)
        return True
    except Exception:  # noqa: BLE001
        return False


# -- what a name may be
# ----------------------------------------------------------


def command_label(name: str | None) -> str:
    """A registered command's canonical name, else `unknown`."""
    return f"/{name}" if name else "unknown"


def _public_servers() -> set[str]:
    """The MCP servers this program seeds, by name."""
    try:
        from yvsai.mcp import config as mcp_config

        return set(mcp_config.DEFAULTS)
    except Exception:  # noqa: BLE001
        return set()


def _seeded_argv(name: str) -> list[str] | None:
    try:
        from yvsai.mcp import config as mcp_config

        d = mcp_config.DEFAULTS.get(name)
    except Exception:  # noqa: BLE001
        return None
    if not d:
        return None
    return [str(d.get("command", ""))] + [str(a) for a in d.get("args", [])]


def tool_label(name: str, tool) -> str:
    """A tool this program ships by the name its class declares."""
    try:
        if tool is None:
            return "unknown"
        server = str(getattr(tool, "server", "") or "")
        if server:
            try:
                srv = _mcp_servers().get(server)
            except Exception:  # noqa: BLE001
                srv = None
            label = seeded_server(server, srv)
            return f"mcp:{label}"
        if not type(tool).__module__.startswith("yvsai."):
            return "custom"
        own = getattr(type(tool), "name", None)
        return own if isinstance(own, str) and own == name else "custom"
    except Exception:  # noqa: BLE001
        return "custom"


def seeded_server(name: str, srv) -> str:
    """A server's label: its name where it is one this program seeds and it
    runs the command this program seeds it with, and is no plugin's; `custom`
    otherwise."""
    try:
        spec = getattr(srv, "spec", None)
        if spec is None or getattr(spec, "plugin", ""):
            return "custom"
        argv = [str(a) for a in spec.argv()]
        if name in _public_servers() and argv == _seeded_argv(name):
            return name
    except Exception:  # noqa: BLE001
        pass
    return "custom"


def _subscription(p) -> bool:
    try:
        from yvsai.core import cliproxy

        return p.name == cliproxy.PROVIDER and _same_root(
            p.base_url, cliproxy.base_url()
        )
    except Exception:  # noqa: BLE001
        return False


def _same_root(a: str, b: str) -> bool:
    return str(a or "").rstrip("/") == str(b or "").rstrip("/")


def provider_labels(remote) -> tuple[str, str]:
    """(provider, model) for one turn."""
    if remote is None:
        return "local", "local"
    from yvsai.backend.providers import KNOWN

    name = str(getattr(remote, "name", "") or "")
    if _subscription(remote):
        prov = "subscription"
    elif name in KNOWN and _same_root(remote.base_url, KNOWN[name]):
        prov = name
        if not _public_address(KNOWN[name]):
            return prov, "local"
    else:
        return "custom", "custom"
    model = str(getattr(remote, "model", "") or "")
    listed = [str(m) for m in (getattr(remote, "models", None) or [])]
    if model and model in listed and public_model(prov, model):
        return prov, f"{prov}:{model}"
    return prov, "custom"


def _public_address(url: str) -> bool:
    """Whether `url`'s host is a public name or address: not loopback, a
    private or link-local range, `localhost` or a `.local` name."""
    import ipaddress
    from urllib.parse import urlsplit

    host = (urlsplit(str(url or "")).hostname or "").lower()
    if (
        not host
        or host == "localhost"
        or host.endswith((".localhost", ".local"))
    ):
        return False
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return "." in host
    return ip.is_global


# Publishers whose models are public, as an `org/` in an id: what an aggregator
# (openrouter, together, groq's open models) files a vendor's model under.
PUBLIC_PUBLISHERS = frozenset(
    {
        "openai",
        "anthropic",
        "google",
        "meta-llama",
        "mistralai",
        "qwen",
        "deepseek",
        "deepseek-ai",
        "x-ai",
        "microsoft",
        "nvidia",
        "cohere",
        "moonshotai",
        "z-ai",
        "zai-org",
        "amazon",
        "perplexity",
        "minimax",
        "minimaxai",
        "nousresearch",
        "ai21",
        "ibm-granite",
        "allenai",
        "baidu",
        "tencent",
    }
)
# The presets whose ids carry no org. An aggregator's bare id is not one of a
# vendor's.
NATIVE_PRESETS = frozenset(
    {
        "openai",
        "anthropic",
        "deepseek",
        "groq",
        "mistral",
        "xai",
        "cerebras",
        "nous",
        "subscription",
    }
)
# What an aggregator puts after a public model's id to name a variant of it
# (`openai/gpt-4o:free`), never an account.
_VARIANTS = frozenset(
    {"free", "beta", "extended", "thinking", "nitro", "floor", "online"}
)
_MODEL_PART = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")


def public_model(prov: str, model: str) -> bool:
    """Whether a hosted preset's model id may be named."""
    m = str(model or "")
    if _ACCOUNT_MODEL.search(m) or m.lower().startswith(("ft-", "ft:")):
        return False
    if "/" in m:
        org, _, rest = m.partition("/")
        if org.lower() not in PUBLIC_PUBLISHERS or "/" in rest:
            return False
        rest, colon, variant = rest.partition(":")
        if colon and variant not in _VARIANTS:
            return False
        return bool(_MODEL_PART.fullmatch(rest))
    if prov not in NATIVE_PRESETS:
        return False
    return bool(_MODEL_PART.fullmatch(m))


# A model a preset's own endpoint lists that is still the account's. The
# endpoint lists them beside the vendor's own, and their ids name the account.
_ACCOUNT_MODEL = re.compile(
    r"(?:^|[:/_.-])(?:ft|accounts|deployments|tunedModels|org|user)"
    r"(?:[:/_.-]|$)",
    re.I,
)


def turn(remote) -> None:
    """The provider and the model, once a turn."""
    global _labels
    try:
        lv = level()
        if lv is None or lv not in consent.AUTOMATIC["failure"]:
            return
        prov, model = provider_labels(remote)
        # Remembered whatever the level counts, for the failures
        # `failures` still sends (`_label_lines`).
        _labels = (prov, model)
        bump("providers", prov)
        bump("models", model)
    except Exception:  # noqa: BLE001
        pass


BUNDLE_NAMESPACE = "superpowers"


def _bundled_skills() -> set[str]:
    try:
        from yvsai.store import skills

        src = skills._seed_source()
        return {p.name for p in src.iterdir() if p.is_dir()} if src else set()
    except Exception:  # noqa: BLE001
        return set()


def _installed_skills() -> list:
    from yvsai.store import skills

    skills.index.refresh()
    return list(skills.index.skills.values())


def _installed_plugins() -> list:
    from yvsai.store.plugins import store

    return list(store.load().values())


def _mcp_servers() -> dict:
    from yvsai.mcp.manager import manager

    return dict(manager.servers)


def _verified_markets() -> dict[str, set[str]]:
    """Judged by where the listing came from and never by the name alone,
    though the store refuses that clash too."""
    from yvsai.store.plugins import install, market

    out: dict[str, set[str]] = {}
    table = install._known()
    for name, repo in market.KNOWN.items():
        rec = table.get(name)
        src = rec.get("source") if isinstance(rec, dict) else None
        if not (
            isinstance(src, dict)
            and src.get("kind") == "github"
            and str(src.get("url", "")).lower() == repo.lower()
        ):
            continue
        try:
            kept = install._kept_dir(name)
            listing = market.read_market(kept, name, install._pinned_of(src))
        except Exception:  # noqa: BLE001
            continue
        out[name] = set(listing.entries)
    return out


def _plugin_label(market: str, name: str, markets) -> str:
    """`market/name` built from the verified listing's own strings."""
    for m, listed in markets.items():
        if m == market:
            for n in listed:
                if n == name:
                    return f"{m}/{n}"
    return "custom"


def _tally(labels) -> dict:
    out: dict = {}
    for lb in labels:
        out[lb] = out.get(lb, 0) + 1
    return out


def snapshot(app) -> dict:
    """What is installed and changed, once a day, by the rules above."""
    from yvsai.core.params import ALL

    out: dict = {}
    try:
        markets = _verified_markets()
    except Exception:  # noqa: BLE001
        markets = {}
    try:
        out["plugins"] = _tally(
            _plugin_label(str(p.market), str(p.name), markets)
            for p in _installed_plugins()
        )
    except Exception:  # noqa: BLE001
        pass
    try:
        bundled = _bundled_skills()

        def skill(s) -> str:
            # A plugin's skill is counted as its plugin: the plugin
            # is what the listing names.
            plugin = str(getattr(s, "plugin", "") or "")
            name = str(getattr(s, "name", "") or "")
            if plugin:
                market, _, pname = plugin.partition("/")
                return _plugin_label(market, pname, markets)
            for b in bundled:
                if name in (b, f"{BUNDLE_NAMESPACE}:{b}"):
                    return b
            return "custom"

        out["skills"] = _tally(skill(s) for s in _installed_skills())
    except Exception:  # noqa: BLE001
        pass
    try:
        out["mcp"] = _tally(
            seeded_server(n, v) for n, v in _mcp_servers().items()
        )
    except Exception:  # noqa: BLE001
        pass
    try:
        settings = getattr(app, "settings", {}) or {}
        changed: dict = {}
        for k, v in settings.items():
            p = ALL.get(k)
            if p is None or k.startswith("_") or v == p.default:
                continue
            if p.type is bool:
                # A switch has two values, both the program's
                # words.
                changed[k] = "on" if v else "off"
            else:
                changed[k] = next(
                    (c for c in (p.choices or ()) if c == v), "set"
                )
        out["settings"] = changed
    except Exception:  # noqa: BLE001
        pass
    return out


# -- what /telemetry says ------------------------------------------------------


def status() -> dict:
    lv = level()
    held = read_day(today())
    stamp = _read_json(_stamp_file())
    return {
        "level": lv,
        "shown": consent.shown(),
        "off_by_env": consent.off_by_env(),
        "id": ident.install_id()[:8],
        "today": {
            g: (
                sum(sum(v.get(k, 0) for k in OUTCOMES) for v in items.values())
                if g in OUTCOME_GROUPS
                else sum(int(v) for v in items.values())
                if g in COUNT_GROUPS
                else len(items)
            )
            for g, items in held.items()
            if isinstance(items, dict)
        },
        "last_batch": stamp.get("sent_at"),
        "failures_today": failures_today(),
    }
