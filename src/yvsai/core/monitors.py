"""A plugin's monitors: fenced programs whose new output the model is told."""

from __future__ import annotations

import os
import re
import shutil
import signal
import subprocess
import threading
import weakref
from dataclasses import dataclass
from pathlib import Path

from yvsai import paths
from yvsai.core import trace

# What one note may carry. A monitor that floods is cut to its newest lines and
# the rest counted.
MONITOR_LINES = 40
MONITOR_CHARS = 4_000
NOTE_CHARS = 12_000
# A line is cut here: one 100 KB line is a monitor's whole budget.
LINE_CHARS = 1_000
READ_MAX = 1_000_000
# A stopped monitor is asked to end, then ended.
STOP_WAIT = 1.0


@dataclass
class Run:
    key: str
    plugin: str
    name: str
    description: str
    log: Path
    proc: object
    read_to: int = 0
    held: bytes = b""  # a line begun and not ended
    ended_told: bool = False


_running: dict[str, Run] = {}
_skills: set[str] = set()
_enabled = False
_app_ref = None
_lock = threading.RLock()


def _spawn(argv, **kw):
    """The process starter, a seam for the fence's test."""
    return subprocess.Popen(argv, **kw)


def reset() -> None:
    """Everything stopped and forgotten (tests)."""
    global _enabled, _app_ref
    stop_all()
    with _lock:
        _skills.clear()
        _enabled = False
        _app_ref = None


def enable(app) -> None:
    """This process is a terminal: monitors may run."""
    global _enabled, _app_ref
    with _lock:
        _enabled = True
        try:
            _app_ref = weakref.ref(app)
        except TypeError:
            _app_ref = lambda: app  # noqa: E731


def disable() -> None:
    """The terminal is leaving: every monitor stopped, none started."""
    global _enabled
    with _lock:
        _enabled = False
    stop_all()


def _app():
    return _app_ref() if _app_ref is not None else None


def _scope() -> str:
    return paths.current_scope()


def _wanted(mon, plugin_name: str) -> bool:
    if mon.when == "always":
        return True
    skill = mon.when.split(":", 1)[1] if ":" in mon.when else ""
    full = skill if ":" in skill else f"{plugin_name}:{skill}"
    return full in _skills


def _key(inst, mon) -> str:
    return f"{inst.id}:{mon.name}"


def _log_for(inst, mon) -> Path:
    safe = re.sub(r"[^A-Za-z0-9_.-]", "-", f"{inst.name}-{mon.name}")
    d = paths.session_jobs_dir()
    d.mkdir(parents=True, exist_ok=True)
    return d / f"monitor-{safe}-{os.getpid()}.log"


def _shell() -> str:
    return shutil.which("bash") or "/bin/sh"


def _start(inst, plan, mon) -> Run | None:
    from yvsai.store.plugins import fence

    cwd = os.getcwd()
    try:
        log = _log_for(inst, mon)
        argv = fence.wrap_argv([_shell(), "-c", mon.command], inst, cwd)
        env = fence.env_for(inst, plan)
        with open(log, "ab") as out:
            # Before the start: it may write at once.
            begun = out.tell()
            proc = _spawn(
                argv,
                cwd=cwd,
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=out,
                stderr=subprocess.STDOUT,
                # Its own group, so a stop reaches what it
                # started too.
                start_new_session=True,
            )
    except Exception as e:  # noqa: BLE001
        trace.event(
            "monitor_failed",
            plugin=inst.id,
            monitor=mon.name,
            exc=type(e).__name__,
        )
        return None
    trace.event("monitor_started", plugin=inst.id, monitor=mon.name)
    return Run(
        key=_key(inst, mon),
        plugin=inst.id,
        name=mon.name,
        description=mon.description,
        log=log,
        proc=proc,
        read_to=begun,
    )


def _stop(run: Run) -> None:
    proc = run.proc
    try:
        if proc.poll() is None:
            pid = getattr(proc, "pid", 0)
            if pid:
                try:
                    os.killpg(pid, signal.SIGTERM)
                except OSError:
                    proc.terminate()
            try:
                proc.wait(timeout=STOP_WAIT)
            except subprocess.TimeoutExpired:
                if pid:
                    try:
                        os.killpg(pid, signal.SIGKILL)
                    except OSError:
                        proc.kill()
                proc.wait(timeout=STOP_WAIT)
        elif getattr(proc, "pid", 0):
            # The shell has gone; anything it left in its group
            # goes too.
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except OSError:
                pass
    except Exception:  # noqa: BLE001
        pass
    trace.event("monitor_stopped", plugin=run.plugin, monitor=run.name)


def stop_all() -> None:
    with _lock:
        runs = list(_running.values())
        _running.clear()
    for run in runs:
        _stop(run)


def sync(scope: str | None = None) -> None:
    """What should run, running, and nothing else: each monitor of each plugin
    on here whose `when` holds, started; each one whose plugin is off, gone or
    changed, stopped."""
    if not _enabled:
        return
    from yvsai.store.plugins import loaders

    scope = _scope() if scope is None else scope
    want: dict[str, tuple] = {}
    try:
        for inst, plan in loaders.active(scope):
            for mon in getattr(plan, "monitors", None) or []:
                if _wanted(mon, inst.name):
                    want[_key(inst, mon)] = (inst, plan, mon)
    except Exception:  # noqa: BLE001
        want = {}
    with _lock:
        gone = [r for k, r in _running.items() if k not in want]
        for r in gone:
            _running.pop(r.key, None)
        new = [v for k, v in want.items() if k not in _running]
    for r in gone:
        _stop(r)
    for inst, plan, mon in new:
        run = _start(inst, plan, mon)
        if run is not None:
            with _lock:
                if _enabled and run.key not in _running:
                    _running[run.key] = run
                    continue
            _stop(run)


def skill_loaded(name: str) -> None:
    """A skill was loaded, by `skill_load` or typed by name: a monitor waiting
    on it starts, the first time only."""
    full = str(name or "")
    if not full or not _enabled:
        return
    with _lock:
        if full in _skills:
            return
        _skills.add(full)
    sync()


def _read_new(run: Run) -> tuple[list[str], int]:
    """(whole lines written since the last read, how many were skipped past the
    read cap)."""
    try:
        size = run.log.stat().st_size
    except OSError:
        return [], 0
    if size <= run.read_to:
        return [], 0
    skipped_bytes = 0
    start = run.read_to
    if size - start > READ_MAX:
        skipped_bytes = size - start - READ_MAX
        start = size - READ_MAX
        run.held = b""
    try:
        with open(run.log, "rb") as fh:
            fh.seek(start)
            data = fh.read(size - start)
    except OSError:
        return [], 0
    run.read_to = start + len(data)
    data = run.held + data
    whole, sep, rest = data.rpartition(b"\n")
    run.held = rest if sep else data
    if not sep:
        return [], 1 if skipped_bytes else 0
    lines = whole.decode("utf-8", "replace").split("\n")
    return lines, 1 if skipped_bytes else 0


def _flush_held(run: Run) -> list[str]:
    if run.held:
        text = run.held.decode("utf-8", "replace")
        run.held = b""
        return [text]
    return []


def _body(run: Run, lines: list[str], skipped: int) -> tuple[str, int]:
    """The lines a monitor's block carries and how many were left out."""
    lines = [ln[:LINE_CHARS] for ln in lines]
    cut = max(0, len(lines) - MONITOR_LINES)
    kept = lines[cut:]
    while kept and sum(len(x) + 1 for x in kept) > MONITOR_CHARS:
        kept.pop(0)
        cut += 1
    return "\n".join(kept), cut + skipped


def notice(run: Run, body: str, left: int = 0, code=None) -> str:
    """One monitor's part of the note: what said it and where its log is, in
    this program's words, then its lines in an envelope of their own."""
    from yvsai.core import provenance

    cut = (
        f" {left:,} more line(s) were left out; the whole log is {run.log}."
        if left
        else f" Its log: {run.log}."
    )
    end = (
        f" It has ended, exit {code}, and will not report again."
        if code is not None
        else ""
    )
    note = provenance.system_note(
        f"[System: plugin {run.plugin}'s monitor {run.name} "
        f"({run.description}) wrote new output, below.{cut}{end}]",
        kind="monitor_notice",
    )
    if body.strip():
        note += "\n" + provenance.wrap(
            f"plugin {run.plugin} monitor {run.name}", body, kind="monitor"
        )
    return note


def take_note(app=None) -> str | None:
    """Taken once: what this returns, or counts, is never returned again."""
    if not _enabled:
        return None
    with _lock:
        runs = list(_running.values())
    parts: list[str] = []
    told: list[str] = []
    room = NOTE_CHARS
    for run in runs:
        if run.ended_told:
            continue
        code = run.proc.poll()
        lines, skipped = _read_new(run)
        ended = code is not None and not run.ended_told
        if ended:
            # Read again after it ended: what it wrote last is in
            # now.
            more, sk = _read_new(run)
            lines += more + _flush_held(run)
            skipped += sk
        if not lines and not ended:
            continue
        body, left = _body(run, lines, skipped)
        if len(body) > room:
            body = body[-room:] if room > 0 else ""
            left += 1
        room -= len(body)
        if ended:
            run.ended_told = True
        parts.append(notice(run, body, left, code if ended else None))
        told.append(run.name)
    if not parts:
        return None
    trace.event("monitor_told", monitors=",".join(told))
    _tell_screen(app if app is not None else _app(), told)
    return "\n".join(parts)


def _tell_screen(app, names: list[str]) -> None:
    """One rail row and a toast: the model has been handed this."""
    if app is None:
        return
    try:
        from yvsai.ui import render, toasts

        t = getattr(app, "t", None)
        text = ", ".join(names)
        if t is not None:
            render.notice_row(
                "Monitor", text, t, tail="model is told", mark="◍"
            )
        toasts.say(app, "◍", "a monitor reported", [text], tone="ok")
    except Exception:  # noqa: BLE001
        pass


def running() -> list[Run]:
    with _lock:
        return list(_running.values())
