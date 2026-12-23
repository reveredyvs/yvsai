"""The model has numbers to compare and a list of them is read by doing the
division in one's head.
"""

from __future__ import annotations

import re

from rich.cells import cell_len

from yvsai.ui import caps

MAX_ROWS = 40
# Past these a block is not read at all.
MAX_LINE = 200
MAX_SOURCE = 20_000
TITLE_W = 48  # cells of a title in the cap
LABEL_W = 24
MIN_BAR = 4
# A bar is never longer than this, so a chart is as wide as its numbers need
# and not a banner the width of the window
MAX_BAR = 40

_EIGHTHS = " ▏▎▍▌▋▊▉"
_FULL = "█"
_CONTROLS = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]|\x1b.|[\x00-\x1f\x7f-\x9f]")
# `title:` and everything after it; the words are stripped in code, since a
# lazy group before `\s*$` costs the square of a run of spaces.
_TITLE = re.compile(r"\s*title\s*:(.*)", re.I)
_NUMBER = re.compile(r"\d[\d,_]*(?:\.\d+)?")
_UNIT = "%µ/"
_SEPARATORS = ":|,"


class NotDrawn(ValueError):
    """Rows that are not a chart, and the words that say why."""


def _clean(s: str) -> str:
    # A tab is a separator, so it becomes spaces before the controls go.
    return _CONTROLS.sub("", s.replace("\t", "  ")).strip()


def title(src: str) -> str:
    for line in (src or "")[:MAX_SOURCE].splitlines():
        if line.strip():
            m = _TITLE.match(line[:MAX_LINE])
            if not m:
                return ""
            return _fit(_clean(m.group(1)), TITLE_W).rstrip()
    return ""


def _row(line: str) -> tuple[str, str, str] | None:
    """(label, number, unit) read from the right end of a row, or None."""
    s = line.rstrip()
    end = len(s)
    j = end
    while j > 0 and end - j < 6 and (s[j - 1].isalpha() or s[j - 1] in _UNIT):
        j -= 1
    unit = s[j:end]
    k = j
    while k > 0 and s[k - 1] == " ":
        k -= 1
    num_end = k
    while k > 0 and (s[k - 1].isdigit() or s[k - 1] in ",_."):
        k -= 1
    number = s[k:num_end]
    if not _NUMBER.fullmatch(number):
        return None
    if k > 0 and s[k - 1] in "+-":
        k -= 1
        number = s[k:num_end]
    head = s[:k]
    if not head or not (head[-1].isspace() or head[-1] in _SEPARATORS):
        return None
    label = head.rstrip()
    if label and label[-1] in _SEPARATORS:
        label = label[:-1].rstrip()
    if not label:
        return None
    gap = s[num_end:j]
    return label, number, (gap + unit) if unit else ""


def _parse(src: str) -> list[tuple[str, float, str]]:
    out: list[tuple[str, float, str]] = []
    if len(src or "") > MAX_SOURCE:
        raise NotDrawn("too long")
    lines = [ln for ln in (src or "").splitlines() if ln.strip()]
    if any(len(ln) > MAX_LINE for ln in lines):
        raise NotDrawn(f"a row too long (at most {MAX_LINE} characters)")
    if lines and _TITLE.match(lines[0]):
        lines = lines[1:]
    if not lines:
        raise NotDrawn("no rows")
    if len(lines) > MAX_ROWS:
        raise NotDrawn(f"too many rows ({len(lines)}, at most {MAX_ROWS})")
    for line in lines:
        got = _row(_clean(line))
        if got is None:
            raise NotDrawn("a row with no number")
        label, number, unit = got
        value = float(number.replace(",", "").replace("_", ""))
        if value < 0:
            raise NotDrawn("a negative value")
        out.append((label, value, (number + unit).strip()))
    return out


def _fit(text: str, cells: int) -> str:
    if cell_len(text) <= cells:
        return text + " " * (cells - cell_len(text))
    cut = ""
    for ch in text:
        if cell_len(cut + ch) > cells - 1:
            break
        cut += ch
    cut += "…"
    return cut + " " * (cells - cell_len(cut))


def _bar(eighths: int, width: int) -> str:
    if caps.ASCII_ON:
        full = min(width, round(eighths / 8))
        return "#" * full + " " * (width - full)
    full, part = divmod(eighths, 8)
    full = min(full, width)
    s = _FULL * full
    if part and full < width:
        s += _EIGHTHS[part]
    return s + " " * (width - cell_len(s))


def rows(src: str, t, room: int) -> list[str]:
    """The chart as rows of ANSI no wider than `room` cells, each ending at the
    default state; `NotDrawn` when the rows are not a chart."""
    from yvsai.ui import render

    data = _parse(src)
    label_w = min(LABEL_W, max(cell_len(lbl) for lbl, _, _ in data))
    value_w = max(cell_len(txt) for _, _, txt in data)
    bar_w = min(MAX_BAR, room - label_w - value_w - 2)
    if bar_w < MIN_BAR:
        label_w = max(4, label_w - (MIN_BAR - bar_w))
        bar_w = room - label_w - value_w - 2
    if bar_w < MIN_BAR:
        raise NotDrawn(f"too narrow for {room} columns")
    top = max(v for _, v, _ in data) or 1.0
    text, accent, muted = (
        render._ansi(t.text),
        render._ansi(t.accent),
        render._ansi(t.muted),
    )
    out = []
    for label, value, shown in data:
        eighths = round(value / top * bar_w * 8)
        out.append(
            f"{text}{_fit(label, label_w)}{render.RESET} "
            f"{accent}{_bar(eighths, bar_w)}{render.RESET} "
            f"{muted}{shown}{render.RESET}"
        )
    return out
