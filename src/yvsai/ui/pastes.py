"""A big paste: one token in the composer, the whole text on the wire."""

from __future__ import annotations

import hashlib
import json
import re
import threading
from pathlib import Path

BIG_LINES = 10
BIG_CHARS = 1000
# What a sent paste shows of itself, above and below the count.
HEAD = 4
TAIL = 2
NOTE_KEEP = 2000

_TOKEN = re.compile(r"\[⧉ text (\d+) · [^\[\]\n]*\]")

_lock = threading.Lock()
_texts: list[str] = []
_index: dict[str, list[list[int]]] | None = None


def reset(forget_disk: bool = True) -> None:
    """Forget every paste of this process; with `forget_disk`, the cache's note
    too."""
    global _index
    with _lock:
        _texts.clear()
        _index = None
    if forget_disk:
        try:
            index_file().unlink()
        except OSError:
            pass


def lines(text: str) -> int:
    """How many lines a user would say the paste is: a trailing line break ends
    the last line and starts none."""
    return text.rstrip("\n").count("\n") + 1


def big(text: str) -> bool:
    return lines(text) > BIG_LINES or len(text) > BIG_CHARS


def size_words(n: int) -> str:
    if n < 1000:
        return f"{n} chars"
    if n < 100_000:
        return f"{n / 1000:.1f}k chars"
    if n < 1_000_000:
        return f"{round(n / 1000)}k chars"
    return f"{n / 1_000_000:.1f}M chars"


def add(text: str) -> int:
    """Keep a paste; its number is its token's."""
    with _lock:
        _texts.append(text)
        return len(_texts)


def text_of(n: int) -> str | None:
    with _lock:
        return _texts[n - 1] if 0 < n <= len(_texts) else None


def token(n: int) -> str:
    text = text_of(n) or ""
    k = lines(text)
    return (
        f"[⧉ text {n} · {k} line{'' if k == 1 else 's'} · "
        f"{size_words(len(text))}]"
    )


def expand(line: str) -> str:
    """The line with every token of this process's pastes put back as the text
    it stands for."""

    def back(m: re.Match) -> str:
        n = int(m.group(1))
        text = text_of(n)
        if text is None or m.group(0) != token(n):
            return m.group(0)
        return text

    return _TOKEN.sub(back, line)


def token_before(text: str, pos: int) -> int:
    """The length of a token of this process's that ends at `pos`, so Backspace
    takes it whole, as it takes an image's marker; 0 for none."""
    m = re.search(_TOKEN.pattern + r"$", text[:pos])
    if m is None or text_of(int(m.group(1))) is None:
        return 0
    return len(m.group(0))


def token_after(text: str, pos: int) -> int:
    """The same, forwards, for Delete."""
    m = re.match(_TOKEN.pattern, text[pos:])
    if m is None or text_of(int(m.group(1))) is None:
        return 0
    return len(m.group(0))


def collapse(line: str) -> str:
    with _lock:
        known = sorted(enumerate(_texts, 1), key=lambda p: -len(p[1]))
    for n, text in known:
        if text and text in line:
            line = line.replace(text, token(n))
    return line


def _spans_here(text: str) -> list[tuple[int, int]]:
    with _lock:
        known = sorted(set(_texts), key=len, reverse=True)
    taken: list[tuple[int, int]] = []
    for paste in known:
        if not paste:
            continue
        at = text.find(paste)
        while at >= 0:
            end = at + len(paste)
            if not any(a < end and at < b for a, b in taken):
                taken.append((at, end))
            at = text.find(paste, end)
    return sorted(taken)


def spans(text: str) -> list[tuple[int, int]]:
    found = _spans_here(text)
    if found:
        return found
    got = _read_index().get(_key(text))
    if not got:
        return []
    out = []
    for pair in got:
        if (
            isinstance(pair, list)
            and len(pair) == 2
            and all(isinstance(x, int) for x in pair)
            and 0 <= pair[0] < pair[1] <= len(text)
        ):
            out.append((pair[0], pair[1]))
    return out


def note(text: str) -> None:
    """Remember where this sent message's pastes sit, for a resume in a process
    that never saw them pasted."""
    found = _spans_here(text)
    if not found:
        return
    entry = {"h": _key(text), "s": [list(p) for p in found]}
    try:
        path = index_file()
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry) + "\n")
        idx = _read_index()
        idx[entry["h"]] = entry["s"]
        if len(idx) > NOTE_KEEP:
            _trim(path)
    except OSError:
        pass


def compact(rows: list[str]) -> tuple[list[str], list[str], list[str]]:
    if len(rows) <= HEAD + TAIL + 1:
        return list(rows), [], []
    return rows[:HEAD], rows[HEAD:-TAIL], rows[-TAIL:]


def index_file() -> Path:
    from yvsai import paths

    return paths.cache_dir() / "pastes.jsonl"


def _key(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", "replace")).hexdigest()[:32]


def _read_index() -> dict[str, list]:
    global _index
    with _lock:
        if _index is not None:
            return _index
    idx: dict[str, list] = {}
    try:
        raw = index_file().read_text(encoding="utf-8", errors="replace")
    except OSError:
        raw = ""
    for line in raw.splitlines():
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if isinstance(entry, dict) and isinstance(entry.get("h"), str):
            if isinstance(entry.get("s"), list):
                idx[entry["h"]] = entry["s"]
    with _lock:
        _index = idx
    return idx


def _trim(path: Path) -> None:
    """Keep the newest half of the note, written through a temporary file that
    carries the pid, so two terminals trimming at once never rename one file
    over the other's."""
    import os

    global _index
    idx = _read_index()
    keep = list(idx.items())[-(NOTE_KEEP // 2) :]
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    tmp.write_text(
        "".join(json.dumps({"h": h, "s": s}) + "\n" for h, s in keep),
        encoding="utf-8",
    )
    os.replace(tmp, path)
    with _lock:
        _index = dict(keep)
