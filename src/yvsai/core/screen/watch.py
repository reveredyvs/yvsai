"""`/screen watch`: the switch, and the one viewer it keeps."""

from __future__ import annotations

import atexit
import json
import os
import select
import subprocess
import threading
import time
from collections.abc import Callable

from yvsai import paths
from yvsai.core import trace
from yvsai.core.screen import private, viewer

# The viewer is this program starting again: an interpreter, the imports, two
# connections. Seconds when it works.
OPEN_WALL = 15.0
CLOSE_WALL = 2.0
CLOSED_BY_PERSON = viewer.CLOSED

_FRACTION = {2: "a half", 3: "a third", 4: "a quarter"}

_lock = threading.RLock()
_wanted: bool | None = None
_proc: subprocess.Popen | None = None
_failed = ""
auto: Callable[[], bool] | None = None
_UNREAD = object()
_size: object = _UNREAD
# Whether `_at_exit` has been handed to the interpreter.
_registered = False
_shown = None
# Held for the write of one line and for the close of the pipe it goes down,
# and for nothing that waits.
_pipe = threading.Lock()
_TELL_MAX = 4000
_SAY_MAX = 200


def persons_display() -> str | None:
    """The display a viewer may draw on: the one this terminal was started on,
    or None when it names none (a console, an ssh session with no forwarding).
    """
    name = os.environ.get("DISPLAY", "").strip()
    return name or None


def _same(target: str, number: int) -> bool:
    """Whether `target` names local display `number`."""
    host, _, rest = target.rpartition(":")
    if host not in ("", "unix"):
        return False
    try:
        return int(rest.split(".")[0]) == number
    except ValueError:
        return False


def _valid(v) -> tuple[int, int] | None:
    """A window's size as a file or a viewer may give one: two whole numbers
    above nought."""
    if (
        isinstance(v, (list, tuple))
        and len(v) == 2
        and all(type(n) is int and 0 < n <= 32767 for n in v)
    ):
        return v[0], v[1]
    return None


def size() -> tuple[int, int] | None:
    """The size the view-only window was last left at, by this process or an
    earlier one; None where nobody has sized one."""
    global _size
    with _lock:
        _reap()
        if _size is _UNREAD:
            try:
                kept = json.loads(paths.screen_view_file().read_text())
            except (OSError, ValueError):
                kept = None
            _size = (
                _valid(kept.get("size")) if isinstance(kept, dict) else None
            )
        return _size


def _remember(v) -> None:
    """Keep a size the viewer reported, here and for the next process."""
    global _size
    got = _valid(v)
    if got is None or got == _size:
        return
    _size = got
    try:
        f = paths.screen_view_file()
        tmp = f.with_name(f"{f.name}.{os.getpid()}.tmp")
        tmp.write_text(json.dumps({"size": list(got)}))
        os.replace(tmp, f)
    except OSError:
        pass


def _heard(p: subprocess.Popen) -> list[dict]:
    """Everything the viewer has said so far, a line a dict: what is waiting on
    its pipe is read now, without waiting for more, and a size it reports is
    remembered."""
    said = p.__dict__.setdefault("_said", [])
    buf = p.__dict__.get("_tail", b"")
    try:
        fd = p.stdout.fileno()
        while len(buf) < 65536 and select.select([fd], [], [], 0)[0]:
            piece = os.read(fd, 4096)
            if not piece:
                break
            buf += piece
    except (OSError, ValueError, AttributeError):
        pass
    *lines, p.__dict__["_tail"] = buf.split(b"\n")
    for ln in lines:
        try:
            one = json.loads(ln)
        except ValueError:
            continue
        if isinstance(one, dict):
            said.append(one)
            if "size" in one and "ok" not in one:
                _remember(one["size"])
    return said


def tell(what: dict) -> None:
    """One line to the open window about what the agent is doing."""
    p = _proc
    if p is None:
        return
    try:
        line = json.dumps(what).encode() + b"\n"
        if len(line) > _TELL_MAX:
            return
        with _pipe:
            os.write(p.stdin.fileno(), line)
    except Exception:  # noqa: BLE001
        pass


def say(text: str) -> None:
    """What the screen call now running is doing, for the window's title."""
    tell({"say": str(text)[:_SAY_MAX]})


def done(how: str) -> None:
    """How the call the window was last told of ended: one of the viewer's
    words for it."""
    tell({"done": how})


def pressed(display, x: int, y: int) -> None:
    """A press landed at (x, y) on `display`, or an act was aimed there."""
    s = _shown
    if s is not None and getattr(s, "display", None) is display:
        tell({"at": [x, y]})


def _at_exit() -> None:
    """As the process ends: hear what the viewer said and nobody read."""
    try:
        with _lock:
            if _proc is not None:
                _heard(_proc)
    except Exception:  # noqa: BLE001
        pass


def _default() -> bool:
    """What "not said" means in this process: the terminal's answer, or no
    where nobody installed one."""
    fn = auto
    if fn is None:
        return False
    try:
        return bool(fn())
    except Exception:  # noqa: BLE001
        return False


def _on() -> bool:
    return _default() if _wanted is None else _wanted


def _reap() -> None:
    """Hear what the viewer has said, and notice one that ended on its own."""
    global _proc, _wanted, _failed, _shown
    p = _proc
    if p is None:
        return
    _heard(p)
    if p.poll() is None:
        return
    # It has gone, so what is on the pipe now is the rest of it.
    said = _heard(p)
    if p.returncode == CLOSED_BY_PERSON:
        _wanted = False
    elif p.returncode == viewer.CANNOT:
        why = next(
            (
                one["error"]
                for one in said
                if isinstance(one.get("error"), str) and one["error"]
            ),
            "the viewer ended",
        )
        _failed = why
        trace.event("screen_watch", ok=False, why=why[:200])
    _proc = _shown = None
    _shut(p)


def _shut(p: subprocess.Popen) -> None:
    for f in (p.stdin, p.stdout):
        try:
            if f is not None:
                # Not while a line is being written down it
                # (`tell`).
                with _pipe:
                    f.close()
        except OSError:
            pass


def wanted() -> bool:
    with _lock:
        _reap()
        return _on()


def failed() -> str:
    with _lock:
        _reap()
        return _failed


def showing() -> bool:
    with _lock:
        _reap()
        return _proc is not None


def _env() -> dict[str, str]:
    """What the viewer runs with: what the screen's own helper gets, and the
    two things Xlib needs to open the PERSON's display."""
    env = private._host_env()
    for k in ("HOME", "XAUTHORITY"):
        if k in os.environ:
            env[k] = os.environ[k]
    return env


def _first_line(p: subprocess.Popen, wall: float) -> dict:
    """The viewer's one line: `{"ok": true, …}` or `{"error": …}`."""
    fd, buf, end = p.stdout.fileno(), b"", time.monotonic() + wall
    while b"\n" not in buf and len(buf) < 4096:
        left = end - time.monotonic()
        if left <= 0:
            return {"error": "the viewer did not answer"}
        if not select.select([fd], [], [], left)[0]:
            continue
        piece = os.read(fd, 4096)
        if not piece:
            return {"error": "the viewer ended before it drew anything"}
        buf += piece
    head, _, rest = buf.partition(b"\n")
    p.__dict__["_tail"] = rest
    try:
        said = json.loads(head)
    except ValueError:
        said = None
    return said if isinstance(said, dict) else {"error": "the viewer ended"}


def _open(s, target: str, wait: bool = True) -> dict:
    """The cookie and the token go down the pipe, which then stays open: its
    closing is what ends the viewer."""
    global _proc, _failed, _registered, _shown
    _failed = ""
    if not _registered:
        atexit.register(_at_exit)
        _registered = True
    spec = {"number": s.number, "target": target}
    left_at = size()
    if left_at is not None:
        spec["size"] = list(left_at)
    argv = paths.self_argv() + ["--screen-view", json.dumps(spec)]
    try:
        p = subprocess.Popen(
            argv,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            env=_env(),
            cwd="/",
            start_new_session=True,
        )
    except OSError as e:
        return {"error": f"the viewer could not be started: {e}"}
    try:
        p.stdin.write(
            json.dumps({"cookie": s.cookie.hex(), "token": s._token}).encode()
            + b"\n"
        )
        p.stdin.flush()
        # From here the pipe carries what the agent is doing (`tell`),
        # to a viewer that may not be reading: never waited on.
        os.set_blocking(p.stdin.fileno(), False)
    except (OSError, ValueError):
        pass
    _proc, _shown = p, s
    if not wait:
        return {}
    said = _first_line(p, OPEN_WALL)
    if said.get("ok") is not True:
        _close()
    return said


def _close() -> None:
    global _proc, _shown
    p, _proc, _shown = _proc, None, None
    if p is None:
        return
    try:
        # Not while a line is being written down it (`tell`).
        with _pipe:
            p.stdin.close()
    except OSError:
        pass
    try:
        p.wait(CLOSE_WALL)
    except subprocess.TimeoutExpired:
        p.kill()
        try:
            p.wait(CLOSE_WALL)
        except subprocess.TimeoutExpired:
            pass
    _heard(p)
    _shut(p)


def on() -> str:
    """Switch watching on; the sentence for the user."""
    global _wanted
    with _lock:
        _reap()
        target = persons_display()
        if target is None:
            return (
                "there is no display to watch on: this terminal names "
                "none (DISPLAY is not set), so a window has nowhere to "
                "open"
            )
        s = private.current()
        running = s.alive
        if running and _same(target, s.number):
            return (
                f"{target} is the private screen itself, not a display "
                "of yours — nothing was opened"
            )
        if _proc is not None:
            return f"already watching, in a view-only window on {target}"
        if not running:
            _wanted = True
            return (
                "watching is on — no private screen is running yet; a "
                f"view-only window opens on {target} when one starts"
            )
        said = _open(s, target)
        if said.get("ok") is not True:
            why = said.get("error")
            return "could not watch: " + (
                why if isinstance(why, str) and why else "the viewer ended"
            )
        _wanted = True
        n, at = said.get("shrunk"), _valid(said.get("size"))
        if type(n) is int and n > 1:
            how = f", at {_FRACTION.get(n, f'1/{n}')} of its size"
        elif said.get("fitted") is True:
            # Scaled to the largest that sits inside the display,
            # where the screen at its own size would not.
            how = ", fitted to your display"
        elif n == 0 and at is not None:
            how = f", {at[0]}×{at[1]} as you left it"
        else:
            how = ""
        return (
            f"watching: a view-only window on {target}{how}, which you "
            "can resize — close it or type /screen watch off to stop"
        )


def off() -> str:
    """Switch watching off and close the window."""
    global _wanted, _failed
    with _lock:
        _reap()
        was = _on() or _proc is not None
        _wanted = False
        _failed = ""
        _close()
        return "stopped watching" if was else "not watching"


def forget() -> None:
    """No window, and nobody having said: this process's end, and a test's."""
    global _wanted, _failed
    with _lock:
        _close()
        _wanted = None
        _failed = ""


def screen_started(s) -> None:
    """A screen is up: open the window if watching is wanted."""
    with _lock:
        _reap()
        if not _on():
            return
        target = persons_display()
        if target is None or _same(target, s.number):
            return
        _close()
        said = _open(s, target, wait=False)
        if said.get("error"):
            trace.event("screen_watch", ok=False, why=str(said["error"])[:200])
