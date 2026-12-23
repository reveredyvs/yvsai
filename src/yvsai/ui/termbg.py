"""What colour is the terminal's background, asked once at boot."""

from __future__ import annotations

import os
import re
import select
import time

from yvsai.ui import colourmath as cm

TIMES = ("night", "dusk", "dawn", "day")

QUERY = b"\x1b]11;?\x1b\\"
ATTRIBUTES = b"\x1b[c"
WAIT_S = 0.15

_REPLY = re.compile(
    rb"\x1b\]11;rgb:([0-9a-fA-F]{1,4})/([0-9a-fA-F]{1,4})/([0-9a-fA-F]{1,4})"
    rb"(?:\x07|\x1b\\)"
)
_DA1 = re.compile(rb"\x1b\[\?[0-9;]*c")


def parse(data: bytes) -> tuple[int, int, int] | None:
    """The background in a reply, as 0..255 channels, or None."""
    m = _REPLY.search(data)
    if not m:
        return None
    out = []
    for digits in m.groups():
        top = 16 ** len(digits) - 1
        out.append(round(int(digits, 16) / top * 255))
    return out[0], out[1], out[2]


def light_for(rgb: tuple[int, int, int]) -> str:
    """The time of day whose ground sits nearest a background this light."""
    L = cm.lightness(cm.rgb_hex(tuple(c / 255 for c in rgb)))
    if L < 0.25:
        return "night"
    if L < 0.5:
        return "dusk"
    if L < 0.9:
        return "dawn"
    return "day"


def from_colorfgbg(value: str | None) -> str | None:
    """`COLORFGBG` is `fg;bg` (rxvt, Konsole, some others), the background
    last; 7 and 15 are the light greys and whites."""
    if not value:
        return None
    last = value.split(";")[-1].strip()
    if not last.isdigit() or ";" not in value:
        return None
    n = int(last)
    if n in (7, 15):
        return "day"
    if 0 <= n <= 6 or n == 8:
        return "night"
    return None


def query(fd: int, timeout: float = WAIT_S) -> bytes:
    """The tty is put in cbreak with no echo for the read and restored however
    it ends."""
    import termios
    import tty

    old = termios.tcgetattr(fd)
    got = b""
    try:
        tty.setcbreak(fd, termios.TCSANOW)
        os.write(fd, QUERY + ATTRIBUTES)
        end = time.monotonic() + timeout
        while not _DA1.search(got):
            left = end - time.monotonic()
            if left <= 0:
                break
            ready, _, _ = select.select([fd], [], [], left)
            if not ready:
                break
            chunk = os.read(fd, 1024)
            if not chunk:
                break
            got += chunk
    finally:
        termios.tcsetattr(fd, termios.TCSANOW, old)
    return got


def ask(fd: int, timeout: float = WAIT_S) -> str | None:
    """The background the terminal on `fd` reports, as `#RRGGBB`, or None: a
    terminal that answers only DA1, one that never answers, and a descriptor
    that is not a terminal all say nothing."""
    try:
        rgb = parse(query(fd, timeout))
    except Exception:  # noqa: BLE001
        return None
    if rgb is None:
        return None
    return "#{:02X}{:02X}{:02X}".format(*rgb)


_UNASKED = object()


def resolve(
    setting: str,
    env,
    fd: int | None,
    timeout: float = WAIT_S,
    reported=_UNASKED,
) -> str:
    """The time of day to use."""
    if setting != "auto":
        return setting if setting in TIMES else "night"
    if reported is _UNASKED:
        reported = ask(fd, timeout) if fd is not None else None
    if reported is not None:
        return light_for(tuple(round(c * 255) for c in cm.hex_rgb(reported)))
    return from_colorfgbg((env or {}).get("COLORFGBG")) or "night"
