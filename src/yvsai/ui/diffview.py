"""An edit's diff, drawn: the Update fold's body and the approval card's."""

from __future__ import annotations

import difflib
import re

from rich.style import Style
from rich.text import Text

from yvsai.ui import colours
from yvsai.ui.theme import Theme

# Two lines this unlike are rewritten, not edited: word emphasis over them is
# noise, so the whole line's text is the change.
SIMILAR = 0.5

_TOKEN = re.compile(r"\w+|\s+|[^\w\s]")

MINUS = "−"  # U+2212; caps.MARKS["minus"] carries its ASCII form

WORD_PAIR = 90_000
WORD_TOTAL = 1_000_000

# What the fold reads of a row, in characters per cell of the band: a row past
# its width is cut and ends in `…` whatever it holds past it.
FOLD_READ = 4


def _notation(ch: str) -> str:
    o = ord(ch)
    if o < 0x20:
        return "^" + chr(o + 0x40)
    if o == 0x7F:
        return "^?"
    return f"<U+{o:04X}>"


def _shown(
    s, cut: int = 0, tabs: bool = False
) -> tuple[str, list[tuple[int, int]]]:
    """A line as the diff draws it, and where its notation is."""
    s = str(s or "")
    if cut and len(s) > cut:
        s = s[:cut]
    if not tabs:
        s = s.expandtabs(4)
    if s.isprintable():
        return s, []
    out: list[str] = []
    marks: list[tuple[int, int]] = []
    at = 0
    for ch in s:
        # Deny by default: whatever `isprintable` refuses is named
        if ch.isprintable():
            out.append(ch)
            at += 1
            continue
        rep = _notation(ch)
        marks.append((at, at + len(rep)))
        out.append(rep)
        at += len(rep)
    return "".join(out), marks


def _clean(s: str) -> str:
    return _shown(s)[0]


def _depth(depth) -> colours.Depth:
    if depth is None:
        return colours.detect()
    if isinstance(depth, colours.Depth):
        return depth
    return colours.Depth(str(depth))


def _lexer(path: str) -> str:
    from rich.syntax import Syntax

    try:
        name = Syntax.guess_lexer(str(path or ""), code="")
    except Exception:  # noqa: BLE001
        return "text"
    return "text" if name in ("", "default") else name


def _highlighted(lines: list[str], lexer: str, t: Theme) -> list[Text]:
    """`lines` highlighted as ONE text, so a docstring that spans three rows is
    a string on all three; split back into a Text per line."""
    from rich.syntax import Syntax

    from yvsai.ui import render

    if not lines:
        return []
    code = "\n".join(lines)
    try:
        syn = Syntax(code, lexer, theme=render.syntax_theme(t))
        whole = syn.highlight(code)
        whole.rstrip()
        parts = whole.split("\n", allow_blank=True)
    except Exception:  # noqa: BLE001
        parts = [Text(ln, style=Style(color=t.text)) for ln in lines]
    parts = list(parts)
    while len(parts) < len(lines):
        parts.append(Text(""))
    return parts[: len(lines)]


def _spans(
    a: str, b: str, budget: list[int] | None = None
) -> tuple[list[tuple[int, int]], ...]:
    """The character spans that differ between a removed line and the addition
    it is paired with, one list per side."""
    ta, tb = _TOKEN.findall(a), _TOKEN.findall(b)
    cost = len(ta) * len(tb)
    if cost > WORD_PAIR or (budget is not None and cost > budget[0]):
        return [_whole(a)], [_whole(b)]
    if budget is not None:
        budget[0] -= cost
    sm = difflib.SequenceMatcher(None, ta, tb, autojunk=False)
    if sm.ratio() < SIMILAR:
        return [_whole(a)], [_whole(b)]
    pa = [0]
    for tok in ta:
        pa.append(pa[-1] + len(tok))
    pb = [0]
    for tok in tb:
        pb.append(pb[-1] + len(tok))
    sa: list[tuple[int, int]] = []
    sb: list[tuple[int, int]] = []
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "equal":
            continue
        if i2 > i1 and "".join(ta[i1:i2]).strip():
            sa.append((pa[i1], pa[i2]))
        if j2 > j1 and "".join(tb[j1:j2]).strip():
            sb.append((pb[j1], pb[j2]))
    return sa, sb


def _whole(s: str) -> tuple[int, int]:
    return (len(s) - len(s.lstrip()), len(s.rstrip()))


def _pairs(rows: list[tuple[str, int, str]]):
    """Each change as its removals and its additions: `(minus, plus)` index
    lists, a run of removals and the run of additions after it."""
    i = 0
    while i < len(rows):
        if rows[i][0] != "-" and rows[i][0] != "+":
            i += 1
            continue
        minus = []
        while i < len(rows) and rows[i][0] == "-":
            minus.append(i)
            i += 1
        plus = []
        while i < len(rows) and rows[i][0] == "+":
            plus.append(i)
            i += 1
        yield minus, plus


def _words(rows: list[tuple[str, int, str]]) -> dict[int, list]:
    """Row index → its changed spans."""
    out: dict[int, list] = {}
    budget = [WORD_TOTAL]
    for minus, plus in _pairs(rows):
        for k in range(max(len(minus), len(plus))):
            if k < len(minus) and k < len(plus):
                sa, sb = _spans(rows[minus[k]][2], rows[plus[k]][2], budget)
                out[minus[k]], out[plus[k]] = sa, sb
            elif k < len(minus):
                out[minus[k]] = [_whole(rows[minus[k]][2])]
            else:
                out[plus[k]] = [_whole(rows[plus[k]][2])]
    return out


def texts(
    view: dict, t: Theme, cols: int, depth=None, wrap: bool = False
) -> list[Text]:
    """The diff rows as rich Texts, each at most `cols` cells; a changed row is
    padded to exactly `cols`, so its tint runs to the band edge."""
    d = _depth(depth)
    tinted = d in (colours.Depth.TRUE, colours.Depth.C256)
    cut = 0 if wrap else FOLD_READ * max(1, cols)
    rows: list[tuple[str, int, str]] = []
    raws: list[str] = []
    marks: list[list[tuple[int, int]]] = []
    longer: list[bool] = []
    for r in view.get("lines") or []:
        if len(r) == 2:
            m, raw = r
            n = 0
        else:
            m, n, raw = r
        raw = str(raw or "")
        txt, at = _shown(raw, cut)
        rows.append((str(m), int(n or 0), txt))
        raws.append(raw)
        marks.append(at)
        longer.append(bool(cut) and len(raw) > cut)
    for minus, plus in list(_pairs(rows)):
        for i, j in zip(minus, plus, strict=False):
            if rows[i][2] == rows[j][2] and raws[i] != raws[j]:
                for k in (i, j):
                    txt, marks[k] = _shown(raws[k], cut, tabs=True)
                    rows[k] = (rows[k][0], rows[k][1], txt)
    lexer = _lexer(view.get("path", ""))
    new_side = [i for i, r in enumerate(rows) if r[0] in (" ", "+", "")]
    old_side = [i for i, r in enumerate(rows) if r[0] == "-"]
    code: dict[int, Text] = {}
    for side in (new_side, old_side):
        for i, txt in zip(
            side,
            _highlighted([rows[i][2] for i in side], lexer, t),
            strict=True,
        ):
            code[i] = txt
    words = _words(rows)
    width = max((len(str(n)) for _m, n, _x in rows if n), default=1)
    out: list[Text] = []
    for i, (m, n, txt) in enumerate(rows):
        if not m.strip() and not txt.strip() and not n:
            out.append(Text(""))  # the gap between two hunks
            continue
        line = Text()
        line.append(
            f"{n:>{width}}" if n else " " * width, Style(color=t.muted)
        )
        line.append(" ")
        if m == "-":
            line.append(MINUS, Style(color=t.error, bold=True))
        elif m == "+":
            line.append("+", Style(color=t.ok, bold=True))
        else:
            line.append(" ")
        line.append(" ")
        lead = line.cell_len
        body = code.get(i) or Text(txt)
        line.append_text(body)
        for a, b in marks[i]:
            line.stylize(Style(reverse=True), lead + a, lead + b)
        changed = m in ("-", "+")
        if changed:
            word_bg = t.del_word if m == "-" else t.add_word
            for a, b in words.get(i, []):
                if b <= a:
                    continue
                if tinted:
                    line.stylize(Style(bgcolor=word_bg), lead + a, lead + b)
                else:
                    line.stylize(Style(underline=True), lead + a, lead + b)
        if wrap:
            pieces = _wrapped(line, max(1, cols), lead)
        elif line.cell_len > cols or longer[i]:
            line.truncate(max(0, cols - 1), overflow="crop")
            line.append("…", Style(color=t.muted))
            pieces = [line]
        else:
            pieces = [line]
        for piece in pieces:
            if changed:
                piece.pad_right(max(0, cols - piece.cell_len))
                if tinted:
                    bg = t.del_bg if m == "-" else t.add_bg
                    # Under the words' own tint: a later
                    # span wins, so the line's is laid
                    # first.
                    piece.spans.insert(
                        0, _span(0, len(piece), Style(bgcolor=bg))
                    )
            out.append(piece)
    return out


def _wrapped(line: Text, cols: int, lead: int) -> list[Text]:
    """`line` hard-wrapped at `cols` cells, every piece after the first under a
    blank gutter `lead` cells wide."""
    from rich.cells import get_character_cell_size

    if line.cell_len <= cols:
        return [line]
    lead = min(lead, max(0, cols - 1))
    cuts: list[int] = []
    used = 0
    held = 0  # characters in the piece being filled
    for k, ch in enumerate(line.plain):
        w = get_character_cell_size(ch)
        if used + w > cols and held:
            cuts.append(k)
            used, held = lead, 0
        used += w
        held += 1
    parts = list(line.divide(cuts))
    return parts[:1] + [Text(" " * lead) + p for p in parts[1:]]


def _span(a: int, b: int, style: Style):
    from rich.text import Span

    return Span(a, b, style)


def rows(view: dict, t: Theme, cols: int, depth=None) -> list[str]:
    """The diff as ANSI rows, for the band: one a line, cut at `cols`."""
    d = _depth(depth)
    return [_ansi(x, d) for x in texts(view, t, cols, depth=d)]


def fragments(
    view: dict, t: Theme, cols: int, depth=None
) -> list[list[tuple[str, str]]]:
    """The diff as prompt_toolkit fragments, one list per row, for the approval
    card."""
    d = _depth(depth)
    return [_frags(x, d) for x in texts(view, t, cols, depth=d, wrap=True)]


def _segments(text: Text):
    from yvsai.ui import render

    return text.render(render.console(), end="")


def _ansi(text: Text, d: colours.Depth) -> str:
    from rich.color import ColorSystem

    out = []
    for seg in _segments(text):
        style = seg.style
        if style is None or not seg.text:
            out.append(seg.text)
            continue
        if d is colours.Depth.NONE:
            style = Style(
                bold=style.bold,
                underline=style.underline,
                italic=style.italic,
                reverse=style.reverse,
            )
        out.append(style.render(seg.text, color_system=ColorSystem.TRUECOLOR))
    return "".join(out)


def _hex(c) -> str:
    if c is None:
        return ""
    trip = c.get_truecolor()
    return trip.hex


def _frags(text: Text, d: colours.Depth) -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    for seg in _segments(text):
        if not seg.text:
            continue
        s = seg.style
        bits = []
        if s is not None:
            if d is not colours.Depth.NONE:
                if s.color is not None:
                    bits.append(f"fg:{_hex(s.color)}")
                if s.bgcolor is not None:
                    bits.append(f"bg:{_hex(s.bgcolor)}")
            if s.bold:
                bits.append("bold")
            if s.underline:
                bits.append("underline")
            if s.italic:
                bits.append("italic")
            if s.reverse:
                bits.append("reverse")
        out.append((" ".join(bits), seg.text))
    return out
