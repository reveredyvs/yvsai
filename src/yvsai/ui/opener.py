"""What a click opens, and handing it to the desktop."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import threading
from collections.abc import Callable

from yvsai.core import trace
from yvsai.ui import links

# A path or URL in drawn text. Greedy about trailing punctuation, which is
# taken off after matching.
LINK_RE = re.compile(
    r"(?:https?://[^\s'\"`<>)\]]+"
    r"|(?:~|\.{0,2})?/[^\s'\"`<>)\],;:]+)"
)
_TRAIL = ".,;:)]}'\"`"

# Seconds an opener has to refuse before its silence counts as success. `gio
# open` answers in well under one.
WAIT = 8.0
# xdg-open's exit statuses, as its manual gives them.
_STATUS = {
    1: "the opener did not understand its arguments",
    2: "the file is not there",
    3: "a program the opener needs is not installed",
    4: "the desktop tried to open it and failed",
}
# How long a path is asked whether it exists before it is called absent
STAT_WAIT = 0.3
# What an application a click starts does not inherit
_OURS = ("YVSAI_SESSION", "YVSAI_SCOPE")

_SNAP_ORIG = "_VSCODE_SNAP_ORIG"


def cells(frags: list) -> tuple[str, list[str | None]]:
    """A drawn row's text, and the link token before each character."""
    text: list[str] = []
    tids: list[str | None] = []
    pending: str | None = None
    for frag in frags:
        style, s = frag[0], frag[1]
        if "ZeroWidthEscape" in style:
            ids = links._ID.findall(s or "")
            if ids:
                pending = ids[-1]
            continue
        for ch in s:
            text.append(ch)
            tids.append(pending)
            pending = None
    return "".join(text), tids


class Cut(str):
    pass


# The marker the writers end a broken row with, as prompt_toolkit hands it
# over: the body of `render.SOFT`'s zero-width escape.
_SOFT_BODY = "yvs:wrap"


def at_cell(frags: list, x: int) -> str | None:
    """The link or the existing path under column `x` of a drawn row."""
    text, tids = cells(frags)
    if not 0 <= x < len(text):
        return None
    tid = tids[x]
    if tid is not None:
        url = links.url_of(tid)
        if url:
            return url
    for m in LINK_RE.finditer(text):
        if not m.start() <= x < m.end():
            continue
        tok = m.group(0).rstrip(_TRAIL)
        if x >= m.start() + len(tok) or len(tok) < 3 or "…" in tok:
            return None
        if tok.startswith(("http://", "https://")):
            if not links.ok(tok):
                return None
            if m.end() >= len(text.rstrip()) and _broken(frags):
                return Cut(tok)
            return tok
        return tok if exists(os.path.expanduser(tok)) else None
    return None


def _broken(frags: list) -> bool:
    return any(
        "ZeroWidthEscape" in f[0] and _SOFT_BODY in (f[1] or "") for f in frags
    )


def _shown(text: str) -> str:
    """Every character a terminal would not show, as its notation."""
    from yvsai.ui import diffview

    return diffview._shown(str(text), tabs=True)[0]


def _crop(text: str, cells_: int, keep_end: bool) -> str:
    from yvsai.ui.render import visible_len

    if visible_len(text) <= cells_:
        return text
    out, used = [], 1
    for ch in reversed(text) if keep_end else text:
        w = visible_len(ch)
        if used + w > cells_:
            break
        out.append(ch)
        used += w
    return "…" + "".join(reversed(out)) if keep_end else "".join(out) + "…"


def _pieces(text: str, cells_: int) -> list[str]:
    """`text` broken into rows of at most `cells_` cells, by the cell."""
    from yvsai.ui.render import visible_len

    out, row, used = [], "", 0
    for ch in text:
        w = visible_len(ch)
        if row and used + w > cells_:
            out.append(row)
            row, used = "", 0
        row += ch
        used += w
    if row:
        out.append(row)
    return out


def brief(target: str, cells_: int = 34) -> str:
    """A path as a toast says it on one row: the home folded to `~`, notation
    for what a terminal would not show, cut to `cells_` cells keeping its end,
    which is the file."""
    t = _shown(str(target))
    home = os.path.expanduser("~")
    if home and home != "/" and (t == home or t.startswith(home + "/")):
        t = "~" + t[len(home) :]
    return _crop(t, cells_, keep_end=True)


def say(target: str, cells_: int = 32, rows: int = 3) -> list[str]:
    """What is opening, as at most `rows` toast rows of `cells_` cells."""
    t = str(target)
    if not t.startswith(("http://", "https://")):
        return [brief(t, cells_)]
    try:
        from urllib.parse import urlsplit

        from yvsai.core import fetching

        parts = urlsplit(t)
        host = parts.hostname or ""
        try:
            port = f":{parts.port}" if parts.port else ""
        except ValueError:
            # Out of range: shown as written, never a reason to
            # raise.
            port = ":" + parts.netloc.rpartition("@")[2].rpartition(":")[2]
        try:
            wire = fetching._wire_host(host)
        except Exception:  # noqa: BLE001
            wire = host
        if ":" in wire:  # an IPv6 literal
            wire = f"[{wire}]"
        head = f"{parts.scheme}://{_shown(wire)}{_shown(port)}"
        rest = _shown(parts.path + (f"?{parts.query}" if parts.query else ""))
    except Exception:  # noqa: BLE001
        return [_crop(_shown(t), cells_, keep_end=False)]
    lines = _pieces(head, cells_)
    if len(lines) > rows:
        lines = _pieces(_crop(head, rows * cells_, keep_end=True), cells_)
        lines = lines[-rows:]
    if rest and rest != "/" and len(lines) < rows:
        lines.append(_crop(rest, cells_, keep_end=False))
    return lines


def desktop_env(env: dict | None = None) -> dict:
    """The environment an application the desktop starts should get."""
    out = dict(os.environ if env is None else env)
    for name in _OURS:
        out.pop(name, None)
    for key in [k for k in out if k.endswith(_SNAP_ORIG)]:
        name, orig = key[: -len(_SNAP_ORIG)], out.pop(key)
        if orig:
            out[name] = orig
        else:
            out.pop(name, None)
    return out


def exists(path: str, wait: float = STAT_WAIT) -> bool:
    """The thread is left to the kernel and holds nothing."""
    box: list[bool] = []

    def ask() -> None:
        try:
            box.append(os.path.exists(path))
        except (OSError, ValueError):
            box.append(False)

    t = threading.Thread(target=ask, daemon=True)
    t.start()
    t.join(wait)
    return bool(box and box[0])


def launch(target: str, on_failed: Callable[[str, str], None] | None = None):
    """Hand a path or an http(s) address to the desktop, without waiting."""
    p = str(target)
    if p.startswith(("http://", "https://")):
        if not links.ok(p):
            return False
    else:
        p = os.path.abspath(os.path.expanduser(p))
        if not exists(p):
            return False
    opener = shutil.which("xdg-open") or shutil.which("open")
    if not opener:
        return False
    try:
        proc = subprocess.Popen(
            [opener, p],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
            env=desktop_env(),
        )
    except OSError:
        return False
    _watch(proc, target, on_failed, os.path.basename(opener))
    return True


def _watch(proc, target: str, on_failed, name: str = "xdg-open") -> None:
    """A daemon thread that waits `WAIT` for the opener's exit and says a
    refusal by its status."""

    def wait() -> None:
        try:
            code = proc.wait(timeout=WAIT)
        except subprocess.TimeoutExpired:
            return
        if code == 0:
            return
        meaning = _STATUS.get(code) if name == "xdg-open" else None
        why = f"{name}: exit {code}" + (f" — {meaning}" if meaning else "")
        trace.event("open_failed", target=target, code=code, why=why)
        if on_failed is not None:
            try:
                on_failed(target, why)
            except Exception:  # noqa: BLE001
                pass

    threading.Thread(target=wait, daemon=True).start()
