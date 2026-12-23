"""A fenced block, a table and a sparkline, as rows the window can redraw."""

from __future__ import annotations

import math
import re
import statistics
from dataclasses import dataclass

from rich.style import Style
from rich.text import Text

from yvsai.ui.theme import Theme

# Eight levels, low to high. Each has a one-cell ASCII form in caps.MARKS.
LEVELS = "▁▂▃▄▅▆▇█"

# The most decimals a sparkline's caption says.
PLACES = 6

# Columns of a table are this far apart; there is no box to separate them.
GAP = "   "

# What of a fence's info string is read.
INFO_MAX = 256
# The most digits a place's line number is read with
LINE_DIGITS = 9

_PLACE = re.compile(
    r"^(?P<path>(?:[^\s:]*/)?[^\s:/]*\w\.\w+|[^\s:]+/[^\s:]+)"
    r"(?::(?P<line>\d+)(?:-\d+)?)?$"
)
_NUM = re.compile(r"^(-?\d+(?:\.\d+)?)([a-zA-Zµ%]*)$")


@dataclass(frozen=True)
class Info:
    lang: str  # the lexer's name, "text" where nothing says
    label: str  # what the cap says: `python · roster.py:210`
    first: int  # the gutter's first number


def parse_info(info: str) -> Info:
    """A fence's info string: `python`, `roster.py:210`, `python
    roster.py:210`, `python:roster.py:210`."""
    words = clean(str(info or "")[:INFO_MAX]).split()
    lang = place = ""
    if words:
        head = words[0]
        if _PLACE.match(head):
            place = head
        elif ":" in head and _PLACE.match(head.partition(":")[2]):
            lang, place = head.partition(":")[0], head.partition(":")[2]
        else:
            lang = head
        if not place and len(words) > 1 and _PLACE.match(words[1]):
            place = words[1]
    first = 1
    if place and (m := _PLACE.match(place)) and m.group("line"):
        if len(m.group("line")) <= LINE_DIGITS:
            first = max(1, int(m.group("line")))
    if not lang and place:
        lang = _guess(place)
    lang = lang or "text"
    return Info(lang, f"{lang} · {place}" if place else lang, first)


def _guess(path: str) -> str:
    from rich.syntax import Syntax

    try:
        name = Syntax.guess_lexer(path.partition(":")[0], code="")
    except Exception:  # noqa: BLE001
        return "text"
    return "text" if name in ("", "default") else name


def clean(s: str) -> str:
    from yvsai.ui import render

    s = str(s or "").expandtabs(4)
    return render._CONTROLS.sub("", render._ESCAPES.sub("", s))


# ------------------------------------------------------------------ rows


class Cap:
    """A frame's opening or closing rule, drawn again at any width."""

    __slots__ = ("indent", "label", "floor")

    def __init__(self, indent: str, label: str = "", floor: bool = False):
        self.indent, self.label, self.floor = indent, label, floor


class Row:
    """A row drawn whole and shown cropped: a code line, a table row."""

    __slots__ = ("full", "cells", "gutter")

    def __init__(self, full: str, gutter: int = 0) -> None:
        from yvsai.ui import render

        self.full = full
        self.gutter = gutter
        self.cells = render.visible_len(full)


class Spark:
    """A sparkline, recomposed at each width: how many values fit is the
    width's to say."""

    __slots__ = ("indent", "label", "tokens", "values", "unit")

    def __init__(self, indent, label, tokens, values, unit) -> None:
        self.indent, self.label = indent, label
        self.tokens, self.values, self.unit = tokens, values, unit


KINDS = (Cap, Row, Spark)


def draw(row, t: Theme, cols: int) -> str:
    """One row as ANSI, exactly as wide as it may be at `cols`."""
    from yvsai.ui import render

    if isinstance(row, Cap):
        return render._render_to_line(_cap_markup(row, t, cols))
    if isinstance(row, Spark):
        try:
            return _spark(row, t, cols)
        except Exception:  # noqa: BLE001
            # At a width the first drawing never met.
            return (
                render._crop_ansi(row.indent + " ".join(row.tokens), cols)
                + render.RESET
            )
    if row.cells <= cols:
        return row.full + render.RESET
    return render._crop_ansi(row.full, cols) + render.RESET


def _cap_markup(row: Cap, t: Theme, cols: int) -> str:
    from yvsai.ui import caps, fog, render

    room = max(12, cols - len(row.indent))
    if row.floor:
        rule = caps.rule(caps.CAPS[2], "", "━", caps.CAPS[3], room)
    else:
        # The label cropped to fit inside the rule, never dropped whole
        # the way `caps.rule` drops one that will not fit
        label = clean(row.label)
        label = fog._elide(label, max(1, room - 7)) if label else ""
        rule = caps.rule(caps.CAPS[0], label, "━", caps.CAPS[1], room)
    return f"{row.indent}[{t.border}]{render.esc(rule)}[/]"


def _ansi(text: Text) -> str:
    """A Text as ANSI, whole: no wrap, no crop."""
    from yvsai.ui import render

    c = render.console()
    with c.capture() as cap:
        c.print(text, no_wrap=True, overflow="ignore", crop=False, end="")
    return cap.get()


def code_rows(src: str, info: str, t: Theme, indent: str) -> list:
    """A fenced block as rows: its cap, a gutter of line numbers over the
    highlighted code, and its floor."""
    from rich.syntax import Syntax

    from yvsai.ui import render

    meta = parse_info(info)
    lines = clean(src).rstrip("\n").split("\n")
    code = "\n".join(lines)
    try:
        whole = Syntax(code, meta.lang, theme=render.syntax_theme(t))
        parts = list(whole.highlight(code).split("\n", allow_blank=True))
    except Exception:  # noqa: BLE001
        parts = [Text(ln, style=Style(color=t.text)) for ln in lines]
    while len(parts) < len(lines):
        parts.append(Text(""))
    last = meta.first + len(lines) - 1
    width = len(str(last))
    out: list = [Cap(indent, meta.label)]
    for k, body in enumerate(parts[: len(lines)]):
        body.rstrip()
        row = Text(indent)
        row.append(f"{meta.first + k:>{width}} ", Style(color=t.muted))
        row.append("│", Style(color=t.border))
        row.append(" ")
        gutter = len(row.plain)
        row.append_text(body)
        out.append(Row(_ansi(row), gutter))
    out.append(Cap(indent, floor=True))
    return out


# ----------------------------------------------------------------- tables

_TABLE_RULE = re.compile(r"^\s*\|[\s:|-]+\|\s*$")

MAX_COLS = 32
CELL_MAX = 1000


def _cells(line: str) -> list[str]:
    return [
        c if len(c) <= CELL_MAX else c[: CELL_MAX - 1] + "…"
        for c in (c.strip() for c in line.strip().strip("|").split("|"))
    ]


def _plain(cell: str) -> str:
    return clean(cell).replace("`", "")


def _cell_text(cell: str, style: Style, t: Theme) -> Text:
    """A cell's text, `code` spans in the accent and nothing else read as
    markup: a cell is the model's text."""
    out = Text()
    for i, part in enumerate(clean(cell).split("`")):
        if not part:
            continue
        out.append(part, Style(color=t.accent) if i % 2 else style)
    return out


def table_rows(lines: list[str], t: Theme, indent: str) -> list[Row]:
    """A markdown table as rows: a header, a rule under it as wide as the
    table, and the body, each column as wide as its widest cell and aligned as
    the rule row's colons say."""
    from yvsai.ui import render

    align: list[str] = []
    rows: list[list[str]] = []
    for ln in lines:
        if _TABLE_RULE.match(ln):
            if not align:
                for c in _cells(ln):
                    left, right = c.startswith(":"), c.endswith(":")
                    align.append(
                        "center"
                        if left and right
                        else "right"
                        if right
                        else "left"
                    )
            continue
        cells = _cells(ln)
        if any(cells):
            rows.append(cells)
    if not rows:
        return []
    n = min(len(rows[0]), MAX_COLS)
    rows = [(r + [""] * n)[:n] for r in rows]
    align = (align + ["left"] * n)[:n]
    widths = [
        max(render.visible_len(_plain(r[i])) for r in rows) for i in range(n)
    ]
    out: list[Row] = []
    for k, cells in enumerate(rows):
        style = (
            Style(color=t.label, bold=True) if k == 0 else Style(color=t.text)
        )
        row = Text(indent)
        for i, cell in enumerate(cells):
            text = _cell_text(cell, style, t)
            gap = widths[i] - text.cell_len
            if align[i] == "right":
                text = Text(" " * gap) + text
            elif align[i] == "center":
                text = (
                    Text(" " * (gap // 2))
                    + text
                    + Text(" " * (gap - gap // 2))
                )
            elif i < n - 1:
                text = text + Text(" " * gap)
            if i:
                row.append(GAP)
            row.append_text(text)
        row.rstrip()
        out.append(Row(_ansi(row)))
        if k == 0:
            total = sum(widths) + len(GAP) * (n - 1)
            rule = Text(indent) + Text("─" * total, Style(color=t.border))
            out.append(Row(_ansi(rule)))
    return out


# -------------------------------------------------------------- sparkline


def spark(src: str, info: str, indent: str) -> Spark | None:
    words = str(info or "").split(None, 1)
    label = clean(words[1]).strip() if len(words) > 1 else ""
    tokens = [x for x in re.split(r"[\s,]+", clean(src).strip()) if x]
    values: list[float] = []
    units: set[str] = set()
    for tok in tokens:
        m = _NUM.match(tok)
        if not m:
            return None
        values.append(float(m.group(1)))
        units.add(m.group(2))
    if not values or len(units) > 1:
        return None
    lo, hi = min(values), max(values)
    drawn = (lo, hi, hi - lo, statistics.median(values))
    if not all(math.isfinite(v) for v in drawn):
        return None
    return Spark(indent, label, tokens, values, units.pop())


def _places(tokens: list[str]) -> int:
    """The most decimals any value was written with, so the caption says `6.2s`
    of values written `6.2s`, never `6.200000s`, and never more than `PLACES`
    however many were written."""
    places = max(
        (
            len(m.group(1).partition(".")[2])
            for tok in tokens
            if (m := _NUM.match(tok))
        ),
        default=0,
    )
    return min(places, PLACES)


def _fmt(v: float, places: int, unit: str) -> str:
    return f"{v:.{places}f}{unit}"


def _bars(values: list[float]) -> str:
    lo, hi = min(values), max(values)
    if hi == lo:
        return LEVELS[0] * len(values)
    top = len(LEVELS) - 1
    return "".join(LEVELS[round((v - lo) / (hi - lo) * top)] for v in values)


def _spark(row: Spark, t: Theme, cols: int) -> str:
    """Label, bars, caption: the most recent values that fit, and the caption
    saying how many of how many where that is not all of them."""
    from yvsai.ui import render

    room = max(8, cols - len(row.indent))
    places = _places(row.tokens)
    total = len(row.values)

    def caption(vals: list[float]) -> str:
        bits = [
            f"min {_fmt(min(vals), places, row.unit)}",
            f"median {_fmt(statistics.median(vals), places, row.unit)}",
            f"max {_fmt(max(vals), places, row.unit)}",
        ]
        if len(vals) < total:
            bits.insert(0, f"last {len(vals)} of {total}")
        return " · ".join(bits)

    label = row.label
    for keep_label, keep_caption in (
        (True, True),
        (False, True),
        (False, False),
    ):
        lab = label if keep_label and label else ""
        n = total
        while True:
            vals = row.values[total - n :]
            cap = caption(vals) if keep_caption else ""
            used = (
                (render.visible_len(lab) + 2 if lab else 0)
                + n
                + (2 + render.visible_len(cap) if cap else 0)
            )
            if used <= room or n <= 1:
                break
            n = max(1, n - (used - room))
        if used <= room and (n >= min(total, 8) or not keep_caption):
            break
    line = Text(row.indent)
    if lab:
        line.append(lab, Style(color=t.muted))
        line.append("  ")
    line.append(_bars(vals), Style(color=t.accent))
    if cap:
        line.append("  ")
        line.append(cap, Style(color=t.muted))
    return render._crop_ansi(_ansi(line), cols) + render.RESET
