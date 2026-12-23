"""The words a file tool's row is made of."""

from __future__ import annotations

import math
import os
import re


def home(path) -> str:
    """`path` with the home directory spelled `~`, and nothing else changed."""
    s = str(path if path is not None else "")
    if not s.startswith("/"):
        return s
    mine = os.path.expanduser("~").rstrip("/")
    if not mine or mine == "~":
        return s
    if s == mine:
        return "~"
    if s.startswith(mine + "/"):
        return "~" + s[len(mine) :]
    return s


def count(n: int, one: str, many: str = "") -> str:
    """`1 line`, `2 lines`, `1,234 matches`."""
    n = int(n)
    return f"{n:,} {one if n == 1 else (many or one + 's')}"


def words(text, cells: int) -> str:
    """A query or a sentence; never a path, which elides in the middle instead."""
    # Here and not at the top: a tool module imports this, and the renderer
    # brings rich with it.
    from yvsai.ui.render import visible_len

    s = " ".join(str(text or "").split())
    if visible_len(s) <= cells:
        return s
    out = ""
    for w in s.split(" "):
        nxt = f"{out} {w}" if out else w
        if visible_len(nxt) + 1 > cells:
            break
        out = nxt
    if not out:
        # One word longer than the room: cut it, since a row must say
        # something and a whole word does not fit.
        for ch in s:
            if visible_len(out + ch) + 1 > cells:
                break
            out += ch
    return out.rstrip(" ,;:·—-") + "…"


def line(value) -> str:
    from yvsai.ui.fog import _flat

    if isinstance(value, (list, tuple)):
        items = [str(v) for v in value]
        more = f" +{len(items) - 3}" if len(items) > 3 else ""
        value = ", ".join(items[:3]) + more
    return _flat(str(value if value is not None else ""))


def integer(value, default: int | None = None) -> int | None:
    """An argument the model sent as a number, or as the string of one."""
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


_DECIMAL = re.compile(r"-?(?:\d+\.\d*|\.\d+|\d+(?=[eE]))(?:[eE][-+]?\d+)?")


def decimal(text: str) -> str:
    """One decimal number as a row says it: twelve significant digits."""
    s = str(text).strip()
    if not _DECIMAL.fullmatch(s):
        return text
    mantissa, *exponent = re.split("[eE]", s)
    digits = mantissa.lstrip("-").replace(".", "").lstrip("0")
    if len(digits) <= 12:
        return text
    x = float(s)
    if not math.isfinite(x) or x == 0:
        return text
    if exponent:
        short, fine = f"{x:.12g}", f"{x:.14g}"
    else:
        # Digits before the point, or minus the zeros after it.
        lead = math.floor(math.log10(abs(x))) + 1
        short = _places(x, max(0, 12 - lead))
        fine = _places(x, max(0, 14 - lead))
    if float(short) == x:
        return text
    return short if float(short) == float(fine) else f"≈ {short}"


def _places(x: float, places: int) -> str:
    """`x` to `places` decimal places, trailing zeros and point dropped."""
    out = f"{x:.{places}f}"
    return out.rstrip("0").rstrip(".") if "." in out else out
