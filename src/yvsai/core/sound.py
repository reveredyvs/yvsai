"""Playing a short sound, and never letting that matter."""

from __future__ import annotations

import shutil
import subprocess
import time
from pathlib import Path

# In the order they are looked for. PipeWire first because it is what a current
# desktop actually runs; `paplay` for a PulseAudio box.
PLAYERS = ("pw-play", "paplay", "aplay", "afplay")

# Seconds before the same sound may play again. Five approvals in a second are
# one event to a user; five chimes are a fault.
COOLDOWN = 0.25

BUILTIN = ("query", "gate", "settle")

# When each sound last played, and the players still running.
_last: dict[str, float] = {}
_live: list = []


def forget() -> None:
    """Drop the cooldown and the child list."""
    _last.clear()
    _live.clear()


def find_player(which=shutil.which) -> list[str] | None:
    """The argv prefix of the first player on this machine, or None."""
    for name in PLAYERS:
        if which(name):
            return [name]
    return None


def play(
    path,
    which=shutil.which,
    spawn=subprocess.Popen,
    now=time.monotonic,
) -> bool:
    """Start playing `path`."""
    try:
        # Reap here rather than in a thread. A watcher per sound is the
        # obvious shape and the wrong one.
        _live[:] = [k for k in _live if k.poll() is None]
        key = str(path)
        t = now()
        if t - _last.get(key, float("-inf")) < COOLDOWN:
            return False
        if not Path(path).is_file():
            return False
        argv = find_player(which)
        if argv is None:
            return False
        _last[key] = t
        kid = spawn(
            argv + [str(path)],
            # Never inherited. `pw-play` writes to stdout and
            # `aplay` to stderr, and an inherited stream draws into
            # prompt_toolkit's window.
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        _live.append(kid)
        return True
    except Exception:  # noqa: BLE001
        return False


def sound_file(name: str):
    if name not in BUILTIN:
        return None
    fname = f"{name}.wav"
    try:
        from importlib import resources

        path = Path(str(resources.files("yvsai.data") / "sounds" / fname))
        if path.is_file():
            return path
    except (ImportError, FileNotFoundError, ModuleNotFoundError, OSError):
        pass
    local = Path(__file__).resolve().parent.parent / "data" / "sounds" / fname
    return local if local.is_file() else None
