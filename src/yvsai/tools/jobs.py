"""Commands that outlive the turn that started them."""

from __future__ import annotations

import json
import os
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

from yvsai import paths
from yvsai.core import backend
from yvsai.core.shellkb import SHELL

# What one check may return. A long build produces megabytes, and handing all
# of it back on every poll is how a job fills the window on its own.
MAX_OUTPUT = 20_000

# A title is a few words on one row of the side column.
TITLE_CHARS = 60
DOING_CHARS = 200


def tidy_title(text: object, cap: int = TITLE_CHARS) -> str:
    """One line, single spaces, nothing a terminal would act on, cut."""
    flat = " ".join(str(text or "").split())
    flat = "".join(c for c in flat if c.isprintable())
    return flat[:cap].rstrip()


MAX_JOBS = 64


@dataclass
class Job:
    id: int
    command: str
    log: Path
    started: float
    proc: object | None = None  # a backend Proc: poll/wait/kill/read_new
    finished: float | None = None
    exit: int | None = None
    killed: bool = False
    announced: bool = False
    read_to: int = 0  # bytes of the log already handed over
    stale: bool = False
    session: int | str | None = None
    title: str = ""

    def elapsed(self) -> float:
        return (self.finished or time.time()) - self.started


_jobs: dict[int, Job] = {}
_next_id = 1
_lock = threading.Lock()

# Set by the REPL when the conversation row is created and again on /new. A
# module-level current, in the shape agents.set_self() already uses.
_session: int | str | None = None
# One process, N sessions, a thread per turn. `_jobs` stays process-wide so the
# whole of the scoping is knowing WHICH session is asking.
_local = threading.local()


def set_thread_session(sid: int | str | None) -> None:
    """Point THIS THREAD's job list at a conversation."""
    _local.session = sid


def set_session(sid: int | None) -> None:
    """Point the job list at the conversation that is now current."""
    global _session
    if sid is not None:
        claimed = False
        with _lock:
            for j in _jobs.values():
                if j.session is None:
                    j.session = sid
                    claimed = True
        if claimed:
            _save_index()
    _session = sid


def current_session() -> int | str | None:
    """The conversation in force: this thread's, else this process's."""
    got = getattr(_local, "session", None)
    return _session if got is None else got


def logs_dir() -> Path:
    d = paths.session_jobs_dir()
    d.mkdir(parents=True, exist_ok=True)
    return d


def index_file() -> Path:
    # Deliberately not logs_dir(): this is read at import. Session-scoped
    # when a session is active.
    return paths.session_jobs_dir() / "index.json"


def _save_index() -> None:
    """The list is memory only, and a restart emptied it."""
    try:
        rows = [
            {
                "id": j.id,
                "command": j.command,
                "title": j.title,
                "log": str(j.log),
                "started": j.started,
                "finished": j.finished,
                "exit": j.exit,
                "killed": j.killed,
                "session": j.session,
            }
            for j in _jobs.values()
            if not j.stale or j.session == current_session()
        ]
        tmp = index_file().with_suffix(".tmp")
        tmp.write_text(json.dumps(rows, indent=1))
        tmp.replace(index_file())
    except OSError:
        pass


def _load_index() -> None:
    global _next_id
    try:
        rows = json.loads(index_file().read_text())
    except (OSError, ValueError):
        return
    if not isinstance(rows, list):
        return
    for r in rows:
        try:
            jid = int(r["id"])
            log = Path(r["log"])
        except (KeyError, TypeError, ValueError):
            continue
        finished = r.get("finished")
        if finished is None:
            # It outlived the session that started it, so nobody
            # ever saw it end.
            st = backend.active().stat(str(log))
            finished = (
                st.mtime_ns / 1e9 if st.exists else (r.get("started") or 0.0)
            )
        _jobs[jid] = Job(
            id=jid,
            command=r.get("command", ""),
            title=str(r.get("title") or ""),
            log=log,
            started=r.get("started") or 0.0,
            proc=None,
            finished=finished,
            exit=r.get("exit"),
            killed=bool(r.get("killed")),
            announced=True,
            stale=True,
            session=r.get("session"),
        )
        _next_id = max(_next_id, jid + 1)


def _reap(j: Job) -> None:
    """Ask the process, do not remember."""
    if j.finished is not None or j.proc is None:
        return
    code = j.proc.poll()
    if code is not None:
        j.finished = time.time()
        j.exit = code
        _save_index()
        from yvsai.store import verification

        verification.record(j.command, code, at=j.finished, started=j.started)


def _doing() -> str:
    """The title for a job this thread's call is starting."""
    try:
        from yvsai.tools.registry import registry

        return tidy_title(registry.doing_now(), DOING_CHARS)
    except Exception:  # noqa: BLE001
        return ""


def start(
    command: str, cwd: str | None = None, title: str | None = None
) -> Job:
    """Run a command detached."""
    global _next_id
    with _lock:
        jid = _next_id
        _next_id += 1
    log = logs_dir() / f"job-{jid}-{os.getpid()}.log"
    from yvsai.tools.builtin import _sandbox_argv, _sandbox_env

    # Through the backend, so a job runs wherever the session's work runs.
    proc = backend.active().spawn(
        _sandbox_argv([SHELL, "-c", command], cwd, command),
        cwd=cwd,
        env=_sandbox_env(cwd, command),
        log=str(log),
    )
    j = Job(
        id=jid,
        command=command,
        log=log,
        started=time.time(),
        proc=proc,
        session=current_session(),
        title=_doing() if title is None else tidy_title(title, DOING_CHARS),
    )
    with _lock:
        _jobs[jid] = j
        for old in sorted(_jobs)[:-MAX_JOBS]:
            if _jobs[old].finished is not None:
                _jobs.pop(old, None)
    _save_index()
    return j


def adopt(
    proc, command: str, log: Path, started: float, title: str | None = None
) -> Job:
    """Used when a blocking command passes its timeout."""
    global _next_id
    with _lock:
        jid = _next_id
        _next_id += 1
    try:
        renamed = logs_dir() / f"job-{jid}-{os.getpid()}.log"
        backend.active().rename(str(log), str(renamed))
        log = renamed
    except OSError:
        pass
    with _lock:
        j = Job(
            id=jid,
            command=command,
            log=log,
            started=started,
            proc=proc,
            session=current_session(),
            title=_doing()
            if title is None
            else tidy_title(title, DOING_CHARS),
        )
        _jobs[jid] = j
    _save_index()
    return j


def get(jid: int) -> Job:
    j = _jobs.get(jid)
    if j is None:
        raise KeyError(f"no job {jid}")
    _reap(j)
    return j


def all_jobs() -> list[Job]:
    for j in list(_jobs.values()):
        _reap(j)
    return [_jobs[i] for i in sorted(_jobs)]


def running() -> list[Job]:
    return [j for j in all_jobs() if j.finished is None]


def belongs_here(j: Job) -> bool:
    return j.session == current_session()


def running_note(lead: str, job_id: int, log) -> str:
    """What the model is told while a job RUNS."""
    from yvsai.core import provenance

    return provenance.harness(
        f"{lead}. Its output is delivered to you when it finishes, so do "
        f"not poll for it. Do anything else that does not depend on it, "
        f"then end your turn — the finish wakes you. job_status({job_id}) "
        f"is for progress you need in order to decide something now; "
        f"job_kill({job_id}) stops it. The command came back and the job "
        f"is not finished: if what you need is a moment before its end — "
        f"a server saying it is ready, an error line, a build gone quiet "
        f"— job_watch({job_id}, …) wakes you at that moment (until or "
        f"each a text, every N seconds, quiet N seconds). Log: {log}"
    )


def take_finished() -> list[Job]:
    """Jobs that have finished since the last call."""
    out = []
    for j in all_jobs():
        if (
            j.finished is not None
            and not j.announced
            and not j.killed
            and belongs_here(j)
        ):
            j.announced = True
            out.append(j)
    return out


def status(jid: int) -> dict:
    j = get(jid)
    state = (
        "killed"
        if j.killed
        else "ended with a previous session"
        if j.stale
        else "running"
        if j.finished is None
        else "finished"
    )
    return {
        "id": j.id,
        "command": j.command,
        "state": state,
        "exit": j.exit,
        "elapsed": j.elapsed(),
        "log": str(j.log),
        "session": j.session,
    }


def output(jid: int, since_last: bool = True) -> str:
    """What the job has written."""
    j = get(jid)
    try:
        data = backend.active().read(str(j.log))
    except OSError:
        return ""
    start_at = j.read_to if since_last else 0
    chunk = data[start_at:]
    j.read_to = len(data)
    text = chunk.decode("utf-8", "replace")
    if len(text) > MAX_OUTPUT:
        cut = len(text) - MAX_OUTPUT
        text = (
            f"…[{cut:,} earlier characters in {j.log}]…\n" + text[-MAX_OUTPUT:]
        )
    return text


# Enough of either end to find a line, and far less than a build log.
_EDGE_BYTES = 64_000


def _edge(jid: int, tail: bool) -> list[str]:
    """Non-empty lines from one end of a job's log, without reading it all."""
    try:
        path = get(jid).log
        fs = backend.active()
        at = 0
        if tail:
            at = max(0, fs.stat(str(path)).size - _EDGE_BYTES)
        chunk = fs.read(str(path), at, _EDGE_BYTES)
    except (OSError, KeyError, ValueError):
        return []
    return [
        line
        for line in chunk.decode("utf-8", "replace").splitlines()
        if line.strip()
    ]


def first_line(jid: int) -> str:
    """What it printed first."""
    lines = _edge(jid, tail=False)
    return lines[0][:300] if lines else ""


def last_line(jid: int) -> str:
    """The newest thing it has said."""
    lines = _edge(jid, tail=True)
    return lines[-1][:300] if lines else ""


def kill(jid: int) -> None:
    """Stop a job."""
    j = get(jid)
    j.announced = True
    if j.finished is not None:
        return
    j.killed = True
    if j.proc is None:
        return
    # The backend kills it, because under a sandbox the pid belongs to the
    # guest and a signal sent from this process would land on the host or
    # on nothing.
    try:
        j.proc.kill()
    except Exception:  # noqa: BLE001
        pass
    try:
        j.proc.wait(timeout=5)
    except Exception:  # noqa: BLE001
        pass
    _reap(j)
    j.finished = j.finished or time.time()


def kill_session(sid: int | None) -> None:
    """Stop everything the ending conversation started."""
    for j in list(_jobs.values()):
        if j.finished is None and (j.session == sid or j.session is None):
            try:
                kill(j.id)
            except KeyError:
                pass


def kill_all() -> None:
    for j in list(_jobs.values()):
        try:
            kill(j.id)
        except KeyError:
            pass
    _jobs.clear()
    _watches.clear()


# -- a watch on a running job (tools/job_tools.JobWatch) -----------------

# Whether a wake can be delivered in this process.
CAN_WAKE = False

# What one wake carries, the plugin monitors' figures (`core/monitors`).
WATCH_LINES = 40
WATCH_CHARS = 4_000
WATCH_LINE_CHARS = 1_000
# No count of wakes ends a watch.
WATCH_EVERY_MIN = 10
# How long matching lines are gathered before `each` wakes, so a burst is one
# turn and not forty.
EACH_BATCH = 2.0
# The most of a log one look reads. Past it the look skips to the newest, and
# says how many bytes it never read.
WATCH_READ = 256_000
# How many alternatives one text may name, and how long each may be.
WATCH_ALTS = 8
WATCH_ALT_CHARS = 200


@dataclass
class Watch:
    job: int
    title: str = ""  # the model's few words for what it waits for
    until: tuple[str, ...] = ()
    each: tuple[str, ...] = ()
    every: float = 0.0
    quiet: float = 0.0
    at: int = 0  # bytes of the log already looked at
    held: bytes = b""  # a line whose end has not been written yet
    pending: list[str] = field(default_factory=list)
    skipped: int = 0  # lines dropped from `pending` to keep it bounded
    since: float = 0.0  # when the pending lines began, or the last wake
    heard: float = 0.0  # when the log last grew
    hushed: bool = False
    wakes: int = 0


@dataclass
class Fired:
    """One wake: which job, why, and the lines that go with it."""

    job: int
    command: str
    title: str  # the watch's, else the job's own, else ""
    reason: str
    lines: list[str]
    skipped: int
    ended: str  # why the watch is over, or "" while it goes on
    log: str


_watches: dict[int, Watch] = {}


def _alts(text: object) -> tuple[str, ...]:
    """A watch's text as its alternatives, folded for comparing."""
    out = []
    for part in str(text or "").split("|"):
        part = part.strip()[:WATCH_ALT_CHARS]
        if part:
            out.append(part)
    return tuple(out[:WATCH_ALTS])


def _clock(name: str, value: object) -> float:
    try:
        n = float(value or 0)
    except (TypeError, ValueError):
        raise ValueError(f"{name} is a number of seconds") from None
    if n and n < WATCH_EVERY_MIN:
        raise ValueError(
            f"{name} is at least {WATCH_EVERY_MIN} seconds: under that a "
            f"watch is the polling it is there to replace"
        )
    return n


def set_watch(
    jid: int,
    until: object = "",
    each: object = "",
    every: object = 0,
    quiet: object = 0,
    now: float | None = None,
    title: object = "",
) -> Watch:
    """Watch a running job of this conversation."""
    j = get(int(jid))
    if not belongs_here(j):
        raise KeyError(f"no job {jid}")
    if j.finished is not None or j.killed or j.stale:
        raise ValueError(
            f"job {jid} is not running, so there is nothing to wait for: "
            f"job_status({jid}) reads what it wrote"
        )
    has_until, has_each = (
        bool(str(until or "").strip()),
        bool(str(each or "").strip()),
    )
    u, e = _alts(until), _alts(each)
    if (has_until and not u) or (has_each and not e):
        raise ValueError("the text to wait for is empty")
    n, q = _clock("every", every), _clock("quiet", quiet)
    if sum(bool(x) for x in (u, e, n)) > 1:
        raise ValueError(
            "one of until, each and every a watch — quiet may go beside "
            "any of them"
        )
    if not (u or e or n or q):
        raise ValueError(
            "say what to wait for: until (a line holding this text, once), "
            "each (every such line), every (seconds), or quiet (seconds "
            "with no output)"
        )
    now = time.time() if now is None else now
    at = 0
    if not u:
        try:
            at = int(backend.active().stat(str(j.log)).size or 0)
        except OSError:
            at = 0
    w = Watch(
        job=j.id,
        title=tidy_title(title),
        until=u,
        each=e,
        every=n,
        quiet=q,
        at=at,
        since=now,
        heard=now,
    )
    with _lock:
        _watches[j.id] = w
    return w


def drop_watch(jid: int) -> bool:
    with _lock:
        return _watches.pop(int(jid), None) is not None


def watch_of(jid: int) -> Watch | None:
    return _watches.get(int(jid))


def watching() -> bool:
    return bool(_watches)


def _human(seconds: float) -> str:
    n = int(seconds)
    return f"{n // 60}m" if n >= 60 and n % 60 == 0 else f"{n}s"


def watch_said(jid: int) -> str:
    """The watch in a few words, for the job list and the tool's answer, or ""
    where there is none."""
    w = _watches.get(int(jid)) if str(jid).lstrip("-").isdigit() else None
    if w is None:
        return ""
    parts = []
    if w.until:
        parts.append("until " + " | ".join(f'"{a}"' for a in w.until))
    if w.each:
        parts.append("each " + " | ".join(f'"{a}"' for a in w.each))
    if w.every:
        parts.append(f"every {_human(w.every)}")
    if w.quiet:
        parts.append(f"quiet {_human(w.quiet)}")
    return " · ".join(parts)


def _new_lines(w: Watch, j: Job) -> tuple[list[str], bool]:
    """(whole lines written since the last look, whether the log grew)."""
    fs = backend.active()
    try:
        size = int(fs.stat(str(j.log)).size or 0)
    except OSError:
        return [], False
    if size < w.at:  # truncated under us: start again from its top
        w.at, w.held = 0, b""
    if size == w.at:
        return [], False
    if size - w.at > WATCH_READ:
        # Further behind than one look reads. The newest is what a
        # watch is for; the first line read is a torn one and is
        # dropped.
        w.at, w.held = size - WATCH_READ, b""
        torn = True
    else:
        torn = False
    try:
        chunk = fs.read(str(j.log), w.at, WATCH_READ)
    except OSError:
        return [], False
    w.at += len(chunk)
    data = w.held + chunk
    cut = data.rfind(b"\n")
    if cut < 0:
        w.held = data[-WATCH_LINE_CHARS * 4 :]
        return [], bool(chunk)
    w.held = data[cut + 1 :]
    lines = data[:cut].decode("utf-8", "replace").splitlines()
    if torn and lines:
        lines = lines[1:]
    out = []
    for line in lines:
        line = line.rstrip()
        if not line.strip():
            continue
        if len(line) > WATCH_LINE_CHARS:
            line = line[:WATCH_LINE_CHARS] + "…"
        out.append(line)
    return out, bool(chunk)


def _keep(w: Watch, lines: list[str], now: float) -> None:
    if not lines:
        return
    if not w.pending:
        w.since = now if (w.each or w.until) else w.since
    w.pending.extend(lines)
    over = len(w.pending) - WATCH_LINES
    if over > 0:
        del w.pending[:over]
        w.skipped += over


def _bounded(lines: list[str]) -> tuple[list[str], int]:
    """The tail of `lines` that fits one wake, and how many it left out."""
    kept: list[str] = []
    total = 0
    for line in reversed(lines):
        total += len(line) + 1
        if kept and total > WATCH_CHARS:
            break
        kept.append(line)
    kept.reverse()
    return kept, len(lines) - len(kept)


def _hit(alts: tuple[str, ...], line: str) -> str:
    low = line.casefold()
    for a in alts:
        if a.casefold() in low:
            return a
    return ""


def poll_watches(now: float | None = None) -> list[Fired]:
    """What every watch has to say at `now`."""
    now = time.time() if now is None else now
    out: list[Fired] = []
    for jid, w in list(_watches.items()):
        try:
            j = get(jid)
        except KeyError:
            drop_watch(jid)
            continue
        if j.finished is not None or j.killed or not belongs_here(j):
            drop_watch(jid)
            continue
        lines, grew = _new_lines(w, j)
        if grew:
            w.heard, w.hushed = now, False
        reason, said, done = "", [], False
        if w.until:
            for i, line in enumerate(lines):
                if alt := _hit(w.until, line):
                    reason = f'a line matched "{alt}"'
                    said = lines[max(0, i - 4) : i + 1]
                    done = True
                    break
        elif w.each:
            _keep(w, [ln for ln in lines if _hit(w.each, ln)], now)
            if w.pending and now - w.since >= EACH_BATCH:
                alts = " | ".join(f'"{a}"' for a in w.each)
                n = len(w.pending) + w.skipped
                reason = f"{n} line{'s' if n != 1 else ''} matched {alts}"
                said = w.pending
        elif w.every:
            _keep(w, lines, now)
            if now - w.since >= w.every:
                w.since = now
                if w.pending:
                    reason = f"new output in the last {_human(w.every)}"
                    said = w.pending
        if not reason and w.quiet and not w.hushed:
            if now - w.heard >= w.quiet:
                w.hushed = True
                reason = (
                    f"no output for {_human(now - w.heard)} and it is "
                    f"still running"
                )
        if not reason:
            continue
        said, cut = _bounded(list(said))
        skipped = cut + (w.skipped if said else 0)
        if said:
            w.pending, w.skipped, w.since = [], 0, now
        w.wakes += 1
        ended = ""
        if done:
            ended = "it has what it waited for"
        if ended:
            drop_watch(jid)
        out.append(
            Fired(
                job=j.id,
                command=j.command,
                title=w.title or tidy_title(j.title),
                reason=reason,
                lines=said,
                skipped=skipped,
                ended=ended,
                log=str(j.log),
            )
        )
    return out


# Previous sessions' jobs, as history. Import-time because every entry point
# into this module needs the ids to already be past the highest one used.
_load_index()
