"""The system clipboard: written two ways, read one."""

from __future__ import annotations

import base64
import os
import re
import shutil
import subprocess
import threading

_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]")
# What `links.LinkOutput.write_clipboard` will write: the clipboard, one base64
# body, the string terminator. Nothing else rides that door.
SHAPE = re.compile(r"\x1b\]52;c;[A-Za-z0-9+/=]*\x1b\\")

# Seconds a reader may take before the clipboard is called empty.
READ_WAIT = 2.0
# The largest OSC 52 sequence written.
OSC52_MAX = 1_000_000
# The most a paste reads off the desktop's clipboard: past it nothing is pasted
# and the composer is not handed megabytes it would draw on every key.
PASTE_MAX = 1 << 20


class TooLarge(Exception):
    """The clipboard holds more than `PASTE_MAX` bytes."""


def too_large(text: str) -> bool:
    """Whether `text` is past what OSC 52 carries here (`OSC52_MAX`)."""
    n = len(scrub(text).encode("utf-8"))
    return 4 * ((n + 2) // 3) + 9 > OSC52_MAX


def scrub(text: str) -> str:
    """The text with every control character out but a tab and a line break; a
    carriage return is a line break."""
    t = str(text).replace("\r\n", "\n").replace("\r", "\n")
    return _CONTROL.sub("", t)


def osc52(text: str) -> str:
    body = base64.b64encode(text.encode("utf-8")).decode("ascii")
    return f"\x1b]52;c;{body}\x1b\\"


def _session(env) -> str | None:
    wl, x = env.get("WAYLAND_DISPLAY"), env.get("DISPLAY")
    kind = (env.get("XDG_SESSION_TYPE") or "").lower()
    if wl and x:
        return "wayland" if kind == "wayland" else "x11"
    if wl:
        return "wayland"
    if x:
        return "x11"
    return None


_COPY = {
    "wayland": (("wl-copy",),),
    "x11": (
        ("xclip", "-selection", "clipboard", "-i"),
        ("xsel", "--clipboard", "--input"),
    ),
}
_PASTE = {
    # Text, by name: with no type wl-paste hands over whatever is offered
    # first
    "wayland": (("wl-paste", "--no-newline", "--type", "text"),),
    "x11": (
        ("xclip", "-selection", "clipboard", "-o"),
        ("xsel", "--clipboard", "--output"),
    ),
}


def _pick(table, env, which) -> list[str] | None:
    """The first of the session's tools that is installed, resolved."""
    env = os.environ if env is None else env
    which = which or shutil.which
    for argv in table.get(_session(env) or "", ()):
        path = which(argv[0])
        if path:
            return [path, *argv[1:]]
    return None


def copy_argv(env=None, which=None) -> list[str] | None:
    """The command that writes this session's clipboard, or None."""
    argv = _pick(_COPY, env, which)
    return [_name(argv), *argv[1:]] if argv else None


def paste_argv(env=None, which=None) -> list[str] | None:
    """The command that reads this session's clipboard, or None."""
    argv = _pick(_PASTE, env, which)
    return [_name(argv), *argv[1:]] if argv else None


def _name(argv: list[str]) -> str:
    return os.path.basename(argv[0])


def write(text: str, out=None, env=None, which=None) -> list[str]:
    """Copy `text`, scrubbed, every way there is."""
    text = scrub(text)
    used: list[str] = []
    door = getattr(out, "write_clipboard", None)
    if door is not None and not too_large(text):
        try:
            door(osc52(text))
            used.append("terminal")
        except Exception:  # noqa: BLE001
            pass
    argv = _pick(_COPY, env, which)
    if argv:
        try:
            proc = subprocess.Popen(
                argv,
                stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
        except OSError:
            return used
        used.append(_name(argv))

        def feed() -> None:
            try:
                proc.stdin.write(text.encode("utf-8"))
                proc.stdin.close()
                proc.wait()
            except (OSError, ValueError):
                pass

        threading.Thread(target=feed, daemon=True).start()
    return used


def read(env=None, which=None, wait: float = READ_WAIT) -> str | None:
    """The text on this session's clipboard, or None when there is none,
    nothing here can read it, or the reader does not answer in `wait` seconds.
    """
    import select
    import time

    argv = _pick(_PASTE, env, which)
    if not argv:
        return None
    try:
        proc = subprocess.Popen(
            argv,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
    except OSError:
        return None
    got: list[bytes] = []
    size = 0
    end = time.monotonic() + wait
    try:
        fd = proc.stdout.fileno()
        while True:
            left = end - time.monotonic()
            if left <= 0:
                return None
            ready, _, _ = select.select([fd], [], [], left)
            if not ready:
                return None
            chunk = os.read(fd, 65536)
            if not chunk:
                break
            size += len(chunk)
            if size > PASTE_MAX:
                raise TooLarge(size)
            got.append(chunk)
        code = proc.wait(timeout=max(0.05, end - time.monotonic()))
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return None
    finally:
        if proc.poll() is None:
            proc.kill()
            try:
                proc.wait(timeout=1.0)
            except subprocess.TimeoutExpired:
                pass
        proc.stdout.close()
    if code != 0 or not got:
        return None
    return as_text(b"".join(got))


_NOT_TEXT = (b"\x89PNG", b"\xff\xd8\xff", b"GIF8", b"RIFF", b"BM")


def as_text(data: bytes) -> str | None:
    """The clipboard's bytes as text, or None where they are not text: a
    picture's signature at the front, or a NUL anywhere, which no text a user
    copied holds."""
    if not data or data.startswith(_NOT_TEXT) or b"\x00" in data:
        return None
    return data.decode("utf-8", "replace")
