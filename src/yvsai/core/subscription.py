"""The local endpoint that serves a subscription, started and stopped here."""

from __future__ import annotations

import json
import os
import signal
import subprocess
import time
import urllib.error
import urllib.request
from dataclasses import dataclass

# Long enough for a Go binary to bind a port and answer, short enough that a
# command which will never come up does not hold the turn.
START_TIMEOUT = 20.0
POLL = 0.3


@dataclass
class State:
    running: bool = False
    ours: bool = False  # started here, so ours to stop
    pid: int | None = None
    error: str = ""


_proc: subprocess.Popen | None = None
_url: str = ""


def models_url(base: str) -> str:
    """`/models` under the API root, without doubling the version segment."""
    return str(base or "").rstrip("/") + "/models"


def healthy(base: str, timeout: float = 3.0) -> bool:
    """Is something answering there right now?"""
    if not base:
        return False
    try:
        req = urllib.request.Request(models_url(base), method="GET")
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return 200 <= r.status < 500
    except urllib.error.HTTPError as e:
        # Answering at all is the question. 401 means it is up and
        # wants a key, which is a different problem from nothing
        # listening.
        return 200 <= e.code < 500
    except Exception:  # noqa: BLE001
        return False


def models(base: str, timeout: float = 5.0, key: str = "") -> list[str]:
    """What it says it serves. [] when it cannot be asked."""
    req = urllib.request.Request(models_url(base))
    if key:
        req.add_header("Authorization", f"Bearer {key}")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            d = json.load(r)
    except Exception:  # noqa: BLE001
        return []
    rows = d.get("data") or d.get("models") or []
    out = []
    for m in rows:
        mid = m.get("id") or m.get("name") if isinstance(m, dict) else str(m)
        if mid:
            out.append(str(mid))
    return out


def ensure(
    base: str,
    command,
    timeout: float = START_TIMEOUT,
    env: dict | None = None,
) -> State:
    """Make sure something is serving at `base`."""
    global _proc, _url
    _url = base
    if healthy(base, timeout=3.0):
        # Adopted. Not ours, so not ours to stop.
        return State(running=True, ours=bool(_proc), pid=_pid())
    argv = isinstance(command, (list, tuple))
    if not (command if argv else str(command or "").strip()):
        return State(
            error=(
                f"nothing is serving {base} and no subscription command is set — "
                f"`/set subscription_command '<binary> -config <file>'`"
            )
        )
    try:
        _proc = subprocess.Popen(
            list(command) if argv else command,
            shell=not argv,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            # Its own session, so stopping it reaches the whole
            # pipeline rather than orphaning everything downstream
            # of the shell.
            start_new_session=True,
        )
    except Exception as e:  # noqa: BLE001
        _proc = None
        return State(error=f"could not start it: {e}")
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if _proc.poll() is not None:
            code = _proc.returncode
            _proc = None
            return State(
                error=(
                    f"the command exited with {code} before it "
                    f"answered. Run it by hand to see why."
                )
            )
        if healthy(base, timeout=1.5):
            return State(running=True, ours=True, pid=_proc.pid)
        time.sleep(POLL)
    return State(error=f"nothing answered on {base} within {timeout:.0f}s")


def _pid() -> int | None:
    return _proc.pid if _proc is not None else None


def state(base: str = "") -> State:
    """What is true now, asked rather than recalled."""
    target = base or _url
    up = healthy(target, timeout=2.0) if target else False
    ours = _proc is not None and _proc.poll() is None
    return State(running=up, ours=ours, pid=_pid() if ours else None)


def stop() -> bool:
    """Stop it IF THIS PROGRAM STARTED IT."""
    global _proc
    if _proc is None or _proc.poll() is not None:
        _proc = None
        return False
    try:
        os.killpg(os.getpgid(_proc.pid), signal.SIGTERM)
    except Exception:  # noqa: BLE001
        try:
            _proc.terminate()
        except Exception:  # noqa: BLE001
            pass
    try:
        _proc.wait(timeout=5)
    except Exception:  # noqa: BLE001
        try:
            _proc.kill()
        except Exception:  # noqa: BLE001
            pass
    _proc = None
    return True


def forget() -> None:
    """Drop the handle without stopping anything."""
    global _proc, _url
    _proc = None
    _url = ""
