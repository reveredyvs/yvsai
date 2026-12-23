"""Light that moves on what is working: a shimmer, a sweep, a glint."""

from __future__ import annotations

import math
from functools import lru_cache

from yvsai.ui import colourmath as cm

LEVELS = 6
FILL = "━"

_LEVEL_OF: dict[str, int] = {}


@lru_cache(maxsize=1024)
def _style(base: str, peak: str, level: int) -> str:
    """The style for one step between `base` and `peak`."""
    if level <= 0 or base == peak:
        s = f"fg:{base}"
    elif level >= LEVELS - 1:
        s = f"fg:{peak}"
    else:
        s = f"fg:{cm.mix(peak, base, level / (LEVELS - 1))}"
    _LEVEL_OF.setdefault(s, level)
    return s


def level_of(style: str) -> int:
    return _LEVEL_OF.get(style, 0)


def _level(intensity: float) -> int:
    return round(max(0.0, min(1.0, intensity)) * (LEVELS - 1))


def _bump(d: float, band: float) -> float:
    """A soft band: full at its centre, nothing at `band` cells away."""
    if band <= 0 or d >= band:
        return 0.0
    return 0.5 * (1 + math.cos(math.pi * d / band))


def _at(now: float, period: float, n: int, band: float) -> float:
    """Where the band's centre is: it enters off the left edge and leaves off
    the right, so a band never sits half-drawn at either end."""
    return -band + (now % period) / period * (n + 2 * band)


def _runs(levels: list[int], base: str, peak: str, fill: str) -> list:
    out: list[tuple[str, str]] = []
    for lv in levels:
        st = _style(base, peak, lv)
        if out and out[-1][0] == st:
            out[-1] = (st, out[-1][1] + fill)
        else:
            out.append((st, fill))
    return out


def shimmer(
    text: str,
    now: float,
    base: str,
    peak: str,
    period: float = 2.0,
    band: float = 3.0,
) -> list[tuple[str, str]]:
    """`text` one cell a fragment, a soft highlight crossing it every `period`
    seconds."""
    pos = _at(now, period, len(text), band)
    return [
        (_style(base, peak, _level(_bump(abs(i - pos), band))), ch)
        for i, ch in enumerate(text)
    ]


def sweep(
    n: int,
    now: float,
    base: str,
    peak: str,
    period: float = 3.4,
    band: float = 12.0,
    fill: str = FILL,
) -> list[tuple[str, str]]:
    """`n` cells of fill with a wide band travelling along them."""
    pos = _at(now, period, n, band)
    levels = [_level(_bump(abs(i - pos), band)) for i in range(n)]
    return _runs(levels, base, peak, fill)


def glint(
    n: int,
    since: float,
    now: float,
    base: str,
    peak: str,
    duration: float = 0.9,
    fill: str = FILL,
) -> list[tuple[str, str]] | None:
    """One band across `n` cells over `duration` seconds from `since`, and None
    once it has passed."""
    t = now - since
    if t < 0 or t > duration:
        return None
    band = max(6.0, n / 4)
    pos = -band + t / duration * (n + 2 * band)
    levels = [_level(_bump(abs(i - pos), band)) for i in range(n)]
    return _runs(levels, base, peak, fill)


@lru_cache(maxsize=256)
def sheen(
    n: int, base: str, peak: str, fill: str = FILL
) -> tuple[tuple[str, str], ...]:
    """The band standing still: brightest at the middle of `n` cells and
    nothing at the ends."""
    mid = (n - 1) / 2
    if mid <= 0:
        return ((_style(base, peak, 0), fill * n),) if n else ()
    levels = [
        _level(0.5 * (1 + math.cos(math.pi * (i - mid) / mid)))
        for i in range(n)
    ]
    return tuple(_runs(levels, base, peak, fill))
