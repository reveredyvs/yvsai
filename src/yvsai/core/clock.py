"""What time it is, told to the model without spending the prefix cache."""

from __future__ import annotations

import time


def _zone() -> str:
    """The local zone abbreviation."""
    return time.strftime("%Z") or time.strftime("%z")


def stamp(when: float | None = None) -> str:
    """Date, time and zone."""
    t = time.localtime(when if when is not None else time.time())
    return f"[{time.strftime('%Y-%m-%d %H:%M', t)} {_zone()}]"


def short(when: float | None = None) -> str:
    """Time only."""
    t = time.localtime(when if when is not None else time.time())
    return f"[{time.strftime('%H:%M:%S', t)}]"


def session_line(started: float | None = None) -> str:
    """The line for the environment block."""
    t = time.localtime(started if started is not None else time.time())
    return (
        f"Session started: {time.strftime('%Y-%m-%d %H:%M', t)} {_zone()} "
        f"({time.strftime('%A', t)}). Each message and tool result below "
        f"carries its own time; use those for anything current."
    )


def at(when: float | None = None) -> str:
    """When an envelope's text was made, as its `at=` carries it."""
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(when))


def stamp_user(text: str, when: float | None = None) -> str:
    return f"{stamp(when)} {text}"


def took(seconds, tenths: bool = True) -> str:
    """How long something took, the one way it is said on screen: `17.2s`,
    `1m23s`, `1h23m45s`."""
    try:
        s = float(seconds)
    except (TypeError, ValueError):
        s = 0.0
    if not s > 0:  # below zero, and NaN
        s = 0.0
    if tenths and round(s, 1) < 60:
        return f"{s:.1f}s"
    if not tenths and s < 60:
        return f"{int(s)}s"
    # Whole seconds are counted, never rounded up except the one case
    # tenths make: 59.96 is "60.0s", which is a minute.
    whole = max(int(s), 60) if tenths else int(s)
    m, sec = divmod(whole, 60)
    h, m = divmod(m, 60)
    if h:
        return f"{h}h{m:02d}m{sec:02d}s"
    return f"{m}m{sec:02d}s"
