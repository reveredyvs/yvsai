"""Terminal hyperlinks (OSC 8), with no link state that outlives a cell."""

from __future__ import annotations

import os
import re
import secrets
import threading
from collections import OrderedDict

# The ids of the last links drawn. A link scrolled out of the buffer keeps its
# id until this many newer ones push it out.
LIMIT = 2048
# Longer than any address worth a click, short enough that a cell's open is not
# a page of bytes on every repaint.
MAX_URL = 2000

_SALT = secrets.token_hex(3)
_ID = re.compile(rf"yvl{_SALT}n\d+")
TOKEN = re.compile(r"\x01([^\x01\x02]*)\x02")
_URL = re.compile(r"https?://[^\s<>\"'`]+")
_TRAIL = ".,;:!?)]}'\"`"

_lock = threading.Lock()
_urls: OrderedDict[str, str] = OrderedDict()
_by_url: dict[str, str] = {}
_next = 0

CLOSE = "\x1b]8;;\x1b\\"


def active() -> bool:
    from yvsai.ui import render

    return (
        render.on_screen()
        and render.into_screen()
        and not os.environ.get("YVSAI_NO_LINKS")
    )


def ok(url: str) -> str | None:
    """The address as a terminal is handed it, or None where it must not be:
    not http(s), no host, a control byte or a space anywhere, longer than
    `MAX_URL` once encoded."""
    text = str(url or "")
    if any(ord(c) < 0x21 or 0x7F <= ord(c) <= 0x9F for c in text):
        return None
    if not re.match(r"https?://[^/?#\s]+", text):
        return None
    from yvsai.core import fetching

    try:
        wire = fetching.wire_url(text)
    except Exception:  # noqa: BLE001
        return None
    if len(wire) > MAX_URL or not all(0x21 <= ord(c) <= 0x7E for c in wire):
        return None
    return wire


def _issue(url: str) -> str:
    global _next
    with _lock:
        tid = _by_url.get(url)
        if tid is not None and tid in _urls:
            _urls.move_to_end(tid)
            return tid
        _next += 1
        tid = f"yvl{_SALT}n{_next}"
        _urls[tid] = url
        _by_url[url] = tid
        while len(_urls) > LIMIT:
            old, gone = _urls.popitem(last=False)
            if _by_url.get(gone) == old:
                del _by_url[gone]
        return tid


def url_of(tid: str) -> str | None:
    with _lock:
        return _urls.get(tid)


def mark(text: str, url: str) -> str:
    """`text` with this link's token before every character."""
    tid = _issue(url)
    tok = f"\x01{tid}\x02"
    return "".join(tok + ch for ch in text)


def span(word: str) -> tuple[int, int, str] | None:
    """Where the address in a whole word is, and the address: `(start, end,
    url)` over the word's characters, trailing punctuation left out or None."""
    m = _URL.search(word)
    if not m:
        return None
    s, e = m.start(), m.end()
    opened, closed = word.count("(", s, e), word.count(")", s, e)
    while e > s and word[e - 1] in _TRAIL:
        if word[e - 1] == ")":
            # A closing bracket that the address opened is the
            # address's.
            if opened >= closed:
                break
            closed -= 1
        e -= 1
    url = ok(word[s:e])
    return (s, e, url) if url else None


def mark_piece(piece: str, offset: int, where) -> str:
    if where is None:
        return piece
    s, e, url = where
    a, b = max(0, s - offset), min(len(piece), e - offset)
    if a >= b:
        return piece
    return piece[:a] + mark(piece[a:b], url) + piece[b:]


def strip(text: str) -> str:
    """The text with every token taken out."""
    return TOKEN.sub("", text) if "\x01" in text else text


class LinkOutput:
    """The output proxy: a token it issued becomes one linked cell, and any
    other zero-width escape is dropped."""

    def __init__(self, inner) -> None:
        self._inner = inner
        self._open = False

    def __getattr__(self, name):
        return getattr(self._inner, name)

    def write_raw(self, data: str) -> None:
        # Two tokens on one cell arrive joined; the last is the cell's.
        tids = _ID.findall(data or "")
        if not tids or _ID.sub("", data):
            return
        url = url_of(tids[-1])
        if url is None:
            return
        if self._open:
            self._inner.write_raw(CLOSE)
        self._inner.write_raw(f"\x1b]8;id={tids[-1]};{url}\x1b\\")
        self._open = True

    def write(self, data: str) -> None:
        self._inner.write(data)
        if self._open:
            self._inner.write_raw(CLOSE)
            self._open = False

    def write_clipboard(self, seq: str) -> bool:
        from yvsai.ui import clipboard

        if not clipboard.SHAPE.fullmatch(seq or ""):
            return False
        if self._open:
            self._inner.write_raw(CLOSE)
            self._open = False
        self._inner.write_raw(seq)
        self._inner.flush()
        return True

    def flush(self) -> None:
        if self._open:
            self._inner.write_raw(CLOSE)
            self._open = False
        self._inner.flush()


def guard(inner):
    return LinkOutput(inner)
