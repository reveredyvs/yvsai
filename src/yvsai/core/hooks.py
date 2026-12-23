"""Hooks: run something of yours when something of ours happens."""

from __future__ import annotations

import json
import os
import signal
import subprocess
import threading
import time
from pathlib import Path

from yvsai.core import sound

# What can be hooked.
EVENTS = ("ask", "approval", "turn_end", "session_start", "session_end")

# The events at which a hook's refusal means anything.
GATED = frozenset({"approval"})

# Handler kinds.
KINDS = ("sound", "command")

# What a fresh install does. Three chimes, nothing else.
DEFAULT_HOOKS: dict[str, list[dict]] = {
    "ask": [{"type": "sound", "name": "query"}],
    "approval": [{"type": "sound", "name": "gate"}],
    "turn_end": [{"type": "sound", "name": "settle"}],
    "session_start": [],
    "session_end": [],
}

# config_io writes this into every file here, because JSON has nowhere to put
# the header comment the TOML version carried.
README_KEY = "_readme"


def _clean(event: str, raw, notes: list[str]) -> list[dict]:
    """The handlers in one event's list that are usable, complaining about the
    ones that are not."""
    if not isinstance(raw, list):
        notes.append(f"hooks.json: {event} is not a list — ignored")
        return list(DEFAULT_HOOKS.get(event, []))
    out = []
    for i, h in enumerate(raw):
        where = f"hooks.json: {event}[{i}]"
        if not isinstance(h, dict):
            notes.append(f"{where} is not an object — skipped")
            continue
        kind = h.get("type")
        if kind not in KINDS:
            notes.append(
                f"{where} has type {kind!r}, not one of "
                f"{', '.join(KINDS)} — skipped"
            )
            continue
        if kind == "sound" and not h.get("name"):
            notes.append(f"{where} is a sound with no name — skipped")
            continue
        if kind == "command" and not h.get("command"):
            notes.append(f"{where} is a command with no command — skipped")
            continue
        out.append(h)
    return out


def load(path: Path) -> tuple[dict[str, list[dict]], list[str]]:
    """The hooks in force, and everything worth saying about the file."""
    notes: list[str] = []
    got = {k: list(v) for k, v in DEFAULT_HOOKS.items()}
    try:
        text = Path(path).read_text()
    except OSError:
        return got, notes
    try:
        raw = json.loads(text)
    except (ValueError, TypeError) as e:
        notes.append(f"hooks.json could not be read ({e}) — using defaults")
        return got, notes
    if not isinstance(raw, dict):
        notes.append("hooks.json is not an object — using defaults")
        return got, notes
    for event, handlers in raw.items():
        if event == README_KEY:
            continue
        if event not in EVENTS:
            notes.append(
                f"hooks.json: no event called {event!r} — ignored "
                f"(there is {', '.join(EVENTS)})"
            )
            continue
        got[event] = _clean(event, handlers, notes)
    return got, notes


# Seconds a blocking hook may hold the turn.
TIMEOUT = 5.0

# Players and handlers still running, reaped by the next fire.
_live: list = []


def run_command(
    handler: dict,
    payload: str,
    blocking: bool,
    keep_stdout: bool = False,
    env: dict | None = None,
    argv: list[str] | None = None,
    stop=None,
):
    """Run one command handler."""
    if keep_stdout:
        return _run_keeping(handler, payload, blocking, env, argv, stop)
    cmd = handler["command"]
    kw = {
        "stdin": subprocess.PIPE,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.PIPE,
        "text": True,
    }
    proc = (
        subprocess.Popen(cmd, shell=True, **kw)
        if isinstance(cmd, str)
        else subprocess.Popen(list(cmd), **kw)
    )
    if not blocking:
        # Hand it the payload and walk away. The write can fail if the
        # child has already exited, which is not our problem.
        try:
            proc.stdin.write(payload)
            proc.stdin.close()
        except (OSError, ValueError):
            pass
        _live.append(proc)
        return None
    try:
        _, err = proc.communicate(
            payload, timeout=float(handler.get("timeout", TIMEOUT))
        )
    except subprocess.TimeoutExpired:
        proc.kill()
        # Not a refusal.
        return None
    return proc.returncode, (err or "").strip()


# What a plugin's hook may leave in memory.
KEEP_OUT = 4 << 20
KEEP_ERR = 64 << 10

# How long a finished hook's pipes are drained for.
_DRAIN_S = 0.5

# A plugin's hooks running now, so Esc can end them (`abort_running`), each
# with the stop key of the walk that started it
_running: dict = {}
_running_lock = threading.Lock()
STOPPED = "stopped"
NOT_STARTED = "not started"


def _run_keeping(handler, payload, blocking, env, argv, stop=None):
    """`run_command` for a plugin's hook: bytes in and out, bounded."""
    cmd = argv if argv is not None else handler["command"]
    data = (payload or "").encode("utf-8", "replace")
    out_to = subprocess.PIPE if blocking else subprocess.DEVNULL
    try:
        proc = subprocess.Popen(
            cmd,
            shell=isinstance(cmd, str),
            stdin=subprocess.PIPE,
            stdout=out_to,
            stderr=out_to,
            env=env,
            cwd=handler.get("cwd") or None,
            start_new_session=True,
        )
    except (OSError, ValueError):
        return NOT_STARTED
    limit = float(handler.get("timeout", TIMEOUT))
    if blocking:
        with _running_lock:
            _running[proc] = stop
        if stop is not None and stop.is_set():
            proc._yvsai_aborted = True
            _kill_group(proc)

    def feed():
        try:
            proc.stdin.write(data)
        except (OSError, ValueError):
            pass
        finally:
            try:
                proc.stdin.close()
            except (OSError, ValueError):
                pass

    threading.Thread(target=feed, daemon=True).start()
    if not blocking:
        _live[:] = [p for p in _live if p.poll() is None]
        _live.append(proc)

        def clock():
            try:
                proc.wait(timeout=limit)
            except subprocess.TimeoutExpired:
                _kill_group(proc)

        threading.Thread(target=clock, daemon=True).start()
        return None
    out, err, seen = bytearray(), bytearray(), [0]

    def pump(stream, buf, keep, count=None):
        try:
            while True:
                chunk = stream.read1(65536)
                if not chunk:
                    return
                if count is not None:
                    count[0] += len(chunk)
                room = keep - len(buf)
                if room > 0:
                    buf += chunk[:room]
        except (OSError, ValueError):
            return
        finally:
            try:
                stream.close()
            except (OSError, ValueError):
                pass

    pumps = [
        threading.Thread(
            target=pump, args=(proc.stdout, out, KEEP_OUT, seen), daemon=True
        ),
        threading.Thread(
            target=pump, args=(proc.stderr, err, KEEP_ERR), daemon=True
        ),
    ]
    for t in pumps:
        t.start()
    try:
        proc.wait(timeout=limit)
    except subprocess.TimeoutExpired:
        _kill_group(proc)
        return None
    finally:
        with _running_lock:
            _running.pop(proc, None)
    if getattr(proc, "_yvsai_aborted", False):
        return STOPPED
    deadline = time.monotonic() + _DRAIN_S
    for t in pumps:
        t.join(max(0.0, deadline - time.monotonic()))
    return (
        proc.returncode,
        bytes(err).decode("utf-8", "replace").strip(),
        bytes(out).decode("utf-8", "replace"),
        seen[0],
    )


def _kill_group(proc) -> None:
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except OSError:
        try:
            proc.kill()
        except OSError:
            pass
    try:
        proc.wait(timeout=1.0)
    except subprocess.TimeoutExpired:
        pass


def abort_running(stop=None) -> None:
    """Esc: end the plugin hooks of the walk whose stop key is `stop`, group
    and all."""
    with _running_lock:
        procs = [
            p for p, key in _running.items() if stop is None or key is stop
        ]
    for proc in procs:
        proc._yvsai_aborted = True
        _kill_group(proc)


def fire(
    event: str,
    config: dict[str, list[dict]],
    fields: dict | None = None,
    *,
    play=None,
    run=run_command,
) -> str | None:
    """Run every handler bound to `event`."""
    if play is None:
        play = sound.play
    _live[:] = [p for p in _live if p.poll() is None]
    payload = json.dumps({"event": event, **(fields or {})})
    for handler in config.get(event, []):
        try:
            if handler.get("type") == "sound":
                path = sound.sound_file(str(handler.get("name", "")))
                if path is not None:
                    play(path)
                continue
            blocking = bool(handler.get("blocking")) and event in GATED
            got = run(handler, payload, blocking)
            # Asked here rather than trusted of the runner.
            if not blocking or got is None:
                continue
            code, err = got
            if code == 2:
                return err or "a hook refused it and gave no reason"
        except Exception:  # noqa: BLE001
            continue
    return None


def active(
    config: dict[str, list[dict]], settings, can_play: bool = True
) -> dict[str, list[dict]]:
    """The handlers actually in force, given the switches and the machine."""
    if not settings.get("hooks", True):
        return {}
    if settings.get("sounds", False) and can_play:
        return config
    return {
        event: [h for h in hs if h.get("type") != "sound"]
        for event, hs in config.items()
    }


def turn_end_due(now: float, last_input: float, after: float) -> bool:
    """Whether a finished turn is worth a chime."""
    return now - last_input >= after
