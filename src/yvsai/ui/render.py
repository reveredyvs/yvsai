"""Transcript rendering."""

from __future__ import annotations

import contextlib
import functools

import re
import shutil
import sys
from pathlib import Path
import threading
import time

from yvsai.core.clock import took as _took
from yvsai.core.provenance import RELAYED as _RELAYED

from rich.markup import escape as _rich_escape
from rich.text import Text as RText
from yvsai.ui.theme import Theme

_console = None
_sink = None  # when set, output goes here instead of stdout
# Applied to every string on its way out, when set. None means text leaves as
# written.
_translate = None
# Applied only to what leaves for a terminal with no screen in front of it. A
# skin's icon map (`caps.set_marks`) is this and never `_translate`.
_leaving = None


def set_translate(fn, leaving=None) -> None:
    """Install (or clear) the output translation, and what leaves for stdout
    (`fn` where `leaving` is None)."""
    global _translate, _leaving, _console
    _translate = fn
    _leaving = leaving if leaving is not None else fn
    _console = None


def _out(s: str) -> str:
    return _translate(s) if _translate is not None else s


def _gone(s: str) -> str:
    return _leaving(s) if _leaving is not None else s


class _SinkFile:
    """File-like shim so rich writes into the transcript buffer."""

    def write(self, s: str) -> None:
        if _sink is not None:
            _sink.write(_out(s))

    def flush(self) -> None:
        pass

    def isatty(self) -> bool:
        return True  # keep rich emitting colour


def set_sink(sink) -> None:
    """Route all rendering into `sink` (anything with .write)."""
    global _sink, _console
    _sink = sink
    _console = None


class Kept:
    """A sink that keeps what is written and shows it nowhere: a terminal's,
    before its screen opens and after it closes."""

    def __init__(self) -> None:
        self._parts: list[str] = []

    def write(self, s: str) -> None:
        self._parts.append(s)

    def flush(self) -> None:
        pass

    def lines(self) -> list[str]:
        """What was said, a line each, styles kept; blank lines out."""
        text = "".join(self._parts)
        return [ln for ln in text.splitlines() if plain_text(ln).strip()]


def kept_sink():
    """The current sink where it is a `Kept`, else None."""
    return _sink if isinstance(_sink, Kept) else None


def plain_text(text: str) -> str:
    """`text` without what is drawn in no cell (`_ANSI`)."""
    return _ANSI.sub("", text)


def resized() -> None:
    """Drop the cached Console so the next line is drawn at the new width."""
    global _console
    _console = None


def elide(text, width: int) -> str:
    """Cut a long string in the MIDDLE, keeping both ends."""
    s = str(text or "")
    if width <= 0:
        return ""
    if len(s) <= width:
        return s
    if width <= 3:
        # No room for two ends and a marker. The tail is the
        # identifying half, so it is the half that survives.
        return s[-width:]
    keep = width - 1  # one column for the ellipsis
    head = keep // 2
    tail = keep - head
    return s[:head] + "…" + s[-tail:]


def esc(text: object) -> str:
    """Neutralise rich markup in text we did not write."""
    return _rich_escape("" if text is None else str(text))


def console_for(file, force_terminal: bool = False, depth=None):
    """Build a Console at whatever colour depth this terminal admits to."""
    from rich.console import Console

    from yvsai.ui.colours import detect

    return Console(
        highlight=False,
        soft_wrap=False,
        file=file,
        force_terminal=force_terminal,
        color_system=(depth or detect()).rich,
        width=width() if file is not None else None,
    )


def console():
    """Lazily construct the rich Console (~15ms and ~4MB the first time)."""
    global _console
    cap = getattr(_here, "cap", None)
    if cap is not None:
        if cap.console is None:
            from yvsai.ui.colours import Depth, detect

            deep = None
            if cap.screen and detect() is not Depth.NONE:
                deep = Depth.TRUE
            cap.console = console_for(cap, force_terminal=True, depth=deep)
        return cap.console
    if _console is None:
        if _sink is not None:
            # Into the screen, truecolour whatever the terminal.
            # NO_COLOR stays no colour.
            from yvsai.ui.colours import Depth, detect

            deep = None
            if on_screen() and detect() is not Depth.NONE:
                deep = Depth.TRUE
            _console = console_for(
                _SinkFile(), force_terminal=True, depth=deep
            )
        elif _leaving is not None:
            # Headless with the fallback on, or an icon map: stdout
            # through the same rule, keeping colour if stdout is a
            # terminal.
            _console = console_for(
                _StdoutFile(), force_terminal=sys.stdout.isatty()
            )
        else:
            _console = console_for(None)
    return _console


class _StdoutFile:
    """Stdout, with the output translation applied."""

    def write(self, s: str) -> None:
        sys.stdout.write(_gone(s))

    def flush(self) -> None:
        sys.stdout.flush()

    def isatty(self) -> bool:
        return sys.stdout.isatty()


_width_hook = None


_transcript = None


def on_screen() -> bool:
    """Whether what is rendered now lands on the full-screen app."""
    return _transcript is not None


def set_transcript(tr) -> None:
    """Give the chrome access to the fold machinery, and drop the console."""
    global _transcript, _fog_start, _batch, _console
    _console = None
    _transcript = tr
    _fog_start = None
    _batch = None


def set_width_hook(fn) -> None:
    global _width_hook
    _width_hook = fn


# A drawing at a width, into a list of its own, on this thread alone
# (`drawing_at`).
_here = threading.local()


class _Capture:
    """What a redraw writes into: rows at `cols`, for the screen or not, as the
    drawing they stand in for was."""

    __slots__ = ("cols", "parts", "console", "screen", "head")

    def __init__(self, cols: int, screen: bool) -> None:
        self.head = ""
        self.cols = cols
        self.parts: list[str] = []
        self.console = None
        self.screen = screen

    def write(self, s: str) -> None:
        self.parts.append(_out(s))

    def flush(self) -> None:
        pass

    def isatty(self) -> bool:
        return True  # colour, as into the transcript

    def take(self) -> str:
        text, self.parts = "".join(self.parts), []
        return text


@contextlib.contextmanager
def drawing_at(cols: int):
    """Everything drawn on this thread inside goes into a list at `cols` and
    nothing reaches the sink."""
    prev = getattr(_here, "cap", None)
    cap = _Capture(cols, into_screen())
    _here.cap = cap
    try:
        yield cap
    finally:
        _here.cap = prev


def _redraw_held() -> bool:
    cap = getattr(_here, "cap", None)
    if cap is None:
        return False
    return bool((cap.head + "".join(cap.parts)).rsplit("\n", 1)[-1])


def into_screen() -> bool:
    cap = getattr(_here, "cap", None)
    if cap is not None:
        return cap.screen
    return _transcript is not None and _sink is _transcript


def _flowing_into():
    """The transcript a drawing lands in and is registered with, or None."""
    if getattr(_here, "cap", None) is not None:
        return None
    if _transcript is not None and _sink is _transcript:
        return _transcript
    return None


class Flow:
    """Rows one drawing made, kept as the drawing so a resize makes them again
    at the new width (`Transcript.remember_flow`)."""

    __slots__ = ("draw", "head", "span")

    def __init__(self, draw, head: str = "") -> None:
        self.draw = draw
        self.head = head
        self.span = 0


def flow_begin():
    """Where a drawing that should follow the window starts: a mark for
    `flow_end`, or None where nothing is registered."""
    tr = _flowing_into()
    if tr is None:
        return None
    with tr._lock:
        idx = max(0, len(tr.lines) - 1)
        head = tr.lines[idx] if tr.lines else ""
        return (tr, idx, head, tr.cuts, width())


def flow_end(mark, draw) -> None:
    """Register what was drawn since `mark` as one `Flow` drawn by `draw`."""
    if mark is None:
        return
    tr, idx, head, cuts, began = mark
    flow = Flow(draw, head)
    if not tr.remember_flow(idx, flow, cuts):
        return
    now = width()
    if now != began:
        with drawing_at(now):
            rows = flow_rows(flow)
        tr.put_flow(idx, flow, rows)


def flow_rows(flow: Flow) -> list[str]:
    """The rows `flow` draws at the width of the drawing this runs in."""
    cap = getattr(_here, "cap", None)
    if cap is None:
        raise RuntimeError("flow_rows outside drawing_at")
    cap.take()
    cap.head = flow.head
    try:
        flow.draw()
    finally:
        cap.head = ""
    text = flow.head + cap.take()
    if text.endswith("\n"):
        text = text[:-1]
    return text.split("\n")


def flowing(draw) -> None:
    """Draw now, into the transcript, as a `Flow` that follows the window: the
    one call for a drawing that is a function of its width and nothing else
    that moves."""
    mark = flow_begin()
    draw()
    flow_end(mark, draw)


def width() -> int:
    cap = getattr(_here, "cap", None)
    if cap is not None:
        return cap.cols
    if _width_hook is not None:
        try:
            return max(20, _width_hook() - 2)
        except Exception:  # noqa: BLE001
            pass
    try:
        return shutil.get_terminal_size((100, 30)).columns
    except OSError:
        return 100


# --------------------------------------------------------------------- output


def w(s: str = "") -> None:
    cap = getattr(_here, "cap", None)
    if cap is not None:
        cap.write(s)
        return
    if _sink is not None:
        _sink.write(_out(s))
    else:
        sys.stdout.write(_gone(s))


def flush() -> None:
    if _sink is None and getattr(_here, "cap", None) is None:
        sys.stdout.flush()


def line(s: str = "") -> None:
    w(s + "\n")
    flush()


def rule(t: Theme, label: str = "") -> None:
    cols = width()
    if label:
        bar = "─" * max(4, cols - len(label) - 4)
        console().print(f"[{t.border}]─ {label} {bar}[/]")
    else:
        console().print(f"[{t.border}]{'─' * cols}[/]")


BOLD, ITAL, DIM, RESET = "\x1b[1m", "\x1b[3m", "\x1b[2m", "\x1b[0m"

# Whether the screen's root is drawn in the bold face (`text_weight heavy`,
# `Screen._weight`).
HEAVY = False


def set_heavy(on: bool) -> None:
    global HEAVY
    HEAVY = bool(on)


def _strong(m, t: Theme) -> str:
    """Strong text."""
    lead = _ansi(t.user) if HEAVY else ""
    return f"{lead}{BOLD}{m.group(1)}{RESET}"


_MD_SPANS = (
    (re.compile(r"\*\*(.+?)\*\*"), _strong),
    (re.compile(r"__(.+?)__"), _strong),
    (
        re.compile(r"(?<![\w*])\*(?!\s)(.+?)(?<!\s)\*(?![\w*])"),
        lambda m, t: f"{ITAL}{m.group(1)}{RESET}",
    ),
    (
        re.compile(r"(?<![\w_])_(?!\s)(.+?)(?<!\s)_(?![\w_])"),
        lambda m, t: f"{ITAL}{m.group(1)}{RESET}",
    ),
    (
        re.compile(r"\[([^\]]+)\]\(([^)]+)\)"),
        lambda m, t: (
            f"{_ansi(t.accent)}{m.group(1)}{RESET} {DIM}{m.group(2)}{RESET}"
        ),
    ),
    (re.compile(r"~~(.+?)~~"), lambda m, t: f"\x1b[9m{m.group(1)}{RESET}"),
)


def _ansi(hex_colour: str) -> str:
    h = (hex_colour or "").lstrip("#")
    if len(h) != 6:
        return ""
    return f"\x1b[38;2;{int(h[0:2], 16)};{int(h[2:4], 16)};{int(h[4:6], 16)}m"


def inline_md(text: str, t: Theme) -> str:
    """Render complete inline spans."""
    held: list[str] = []

    def hold(out: str) -> str:
        held.append(out)
        return f"\ue000{len(held) - 1}\ue001"

    text = text.replace("\ue000", "").replace("\ue001", "")
    text = _code_spans(text, hold, t)
    if "$" in text or "\\(" in text:
        from yvsai.ui import caps, mathtext

        if not caps.ASCII_ON:
            text = mathtext.spans(text, hold)

    def styled(out: str) -> str:
        return _ANSI.sub(lambda e: hold(e.group(0)), out)

    for pat, fn in _MD_SPANS:
        # noqa
        text = pat.sub(lambda m: styled(fn(m, t)), text)  # noqa: B023
    if held:
        text = _HELD.sub(lambda m: held[int(m.group(1))], text)
    return text


_HELD = re.compile("\ue000(\\d+)\ue001")
_TICKS = re.compile(r"`+")


def _code_spans(text: str, hold, t: Theme) -> str:
    """`text` with each code span replaced by `hold(drawn span)`."""
    if "`" not in text:
        return text
    runs = list(_TICKS.finditer(text))
    after: list[int | None] = [None] * len(runs)
    seen: dict[int, int] = {}
    for i in range(len(runs) - 1, -1, -1):
        n = len(runs[i].group(0))
        after[i] = seen.get(n)
        seen[n] = i
    out, at, i = [], 0, 0
    while i < len(runs):
        j = after[i]
        if j is None:
            i += 1
            continue
        body = text[runs[i].end() : runs[j].start()].replace("\n", " ")
        if len(body) > 2 and body[0] == body[-1] == " " and body.strip(" "):
            body = body[1:-1]
        out.append(text[at : runs[i].start()])
        out.append(hold(f"{_ansi(t.accent)}{body}{RESET}"))
        at = runs[j].end()
        i = j + 1
    out.append(text[at:])
    return "".join(out)


def open_span_at(text: str, limit: int = 160) -> int:
    """Index where an unterminated inline span begins, or -1."""
    best = -1
    for mark in ("**", "__", "~~"):
        if text.count(mark) % 2:
            best = max(best, text.rfind(mark))
    if text.count("`") % 2:
        best = max(best, text.rfind("`"))
    if text.count("[") > text.count(")"):
        best = max(best, text.rfind("["))
    # Single * and _ only count when they open like emphasis does: preceded
    # by a boundary and followed by a non-space.
    for m in re.finditer(r"(?<![\w*])\*(?!\s)|(?<![\w_])_(?!\s)", text):
        rest = text[m.start() + 1 :]
        closer = re.search(r"(?<!\s)" + re.escape(m.group(0).strip()), rest)
        if closer is None:
            best = max(best, m.start())
    if best >= 0 and len(text) - best > limit:
        return -1
    return best


# Lines whose meaning comes from a prefix. Rendered whole, not streamed.
_BLOCK_LINE = re.compile(
    r"^(#{1,6}\s|[-*+]\s|\d+[.)]\s|>\s?|(-\s*){3,}$"
    r"|(\*\s*){3,}$|(_\s*){3,}$)"
)

# Any inline marker at all. Cheap pre-filter, so plain prose still streams.
_INLINE_MARK = re.compile(
    r"\*\*|__|~~|`|\[[^\]]*\]\(|(?<![\w*])\*(?!\s)"
    r"|(?<![\w_])_(?!\s)"
    # Math, so a line holding a formula is rendered whole: a span split
    # across two emits is two halves neither of which converts.
    r"|\$|\\\("
)

_TABLE_ROW = re.compile(r"^\s*\|.*\|\s*$")
_TABLE_RULE = re.compile(r"^\s*\|[\s:|-]+\|\s*$")


def table_block(rows: list[str], t: Theme, indent: str = "  ") -> None:
    """Render buffered markdown rows as an actual table."""
    from yvsai.ui import codeblock

    try:
        drawn = codeblock.table_rows(rows, t, indent)
    except Exception:  # noqa: BLE001
        drawn = None
    if drawn is None:
        for r in rows:  # never lose content to a rendering failure
            console().print(
                f"{indent}[{t.muted}]{esc(codeblock.clean(r).strip())}[/]",
                no_wrap=True,
                overflow="crop",
            )
        return
    _put_rows(drawn, t)


def _crop_ansi(text: str, cols: int) -> str:
    """Cut a pre-rendered string at `cols` VISIBLE cells, keeping escapes."""
    from rich.cells import get_character_cell_size as cell

    out, seen, i = [], 0, 0
    while i < len(text):
        m = _ANSI.match(text, i)
        if m:
            out.append(m.group(0))
            i = m.end()
            continue
        # A wide glyph that would end past the edge is left out whole:
        # half of one is not a cell, and the row would wrap.
        w_ = cell(text[i])  # one character, never an escape: matched above
        if seen + w_ > cols:
            break
        out.append(text[i])
        seen += w_
        i += 1
    return "".join(out)


@functools.lru_cache(maxsize=64)
def syntax_theme(t: Theme):
    """The highlighter's map, from the theme's syntax roles."""
    from pygments.token import (
        Comment,
        Error,
        Generic,
        Keyword,
        Name,
        Number,
        Operator,
        String,
        Token,
    )
    from rich.style import Style
    from rich.syntax import ANSISyntaxTheme

    def c(colour: str, **kw) -> Style:
        return Style(color=colour, **kw)

    return ANSISyntaxTheme(
        {
            # The root token is the empty tuple and rich never
            # looks it up, so every top-level kind is mapped where
            # it lives
            Token.Text: c(t.text),
            Token.Whitespace: c(t.text),
            Token.Escape: c(t.syn_num),
            Token.Other: c(t.text),
            Token.Literal: c(t.syn_str),
            Name: c(t.text),
            Operator: c(t.text),
            Token.Punctuation: c(t.text),
            Generic: c(t.text),
            Generic.Emph: c(t.text, italic=True),
            Generic.Strong: c(t.text, bold=True),
            Comment: c(t.syn_comment, italic=True),
            Keyword: c(t.syn_kw),
            Keyword.Type: c(t.syn_type),
            Keyword.Constant: c(t.syn_num),
            Operator.Word: c(t.syn_kw),
            Name.Builtin: c(t.syn_fn),
            Name.Function: c(t.syn_fn),
            Name.Attribute: c(t.syn_fn),
            Name.Class: c(t.syn_type, bold=True),
            Name.Decorator: c(t.syn_type),
            Name.Exception: c(t.syn_type),
            Name.Tag: c(t.syn_kw),
            String: c(t.syn_str),
            Number: c(t.syn_num),
            Generic.Inserted: c(t.ok),
            Generic.Deleted: c(t.error),
            Generic.Heading: c(t.primary, bold=True),
            Generic.Subheading: c(t.primary),
            Error: c(t.error),
        }
    )


def code_block(
    src: str, lang: str, t: Theme, indent: str = "  ", draw: bool = True
) -> None:
    """The drawing is `_code_block`."""
    try:
        _code_block(src, lang, t, indent, draw)
    except Exception:  # noqa: BLE001
        _plain_lines(src, indent)


def _plain_lines(src: str, indent: str) -> None:
    """`src` as plain rows, every escape and control byte out: what a drawing
    that failed falls back to."""
    for ln in str(src or "").rstrip("\n").split("\n"):
        w(
            indent
            + _CONTROLS.sub("", _ESCAPES.sub("", ln.expandtabs(4)))
            + "\n"
        )
    flush()


def _code_block(
    src: str, lang: str, t: Theme, indent: str = "  ", draw: bool = True
) -> None:
    """One completed fenced block, inside a frame that names it."""
    from yvsai.ui import codeblock

    src = src.rstrip("\n")
    if not src.strip():
        return
    kind = (str(lang or "").split() or [""])[0].strip().lower()
    why = ""
    if draw and kind in _DRAWN:
        why = _drawn_block(kind, src, t, indent)
        if not why:
            return
    if str(lang or "").split()[:1] == ["spark"]:
        line = codeblock.spark(src, lang, indent)
        try:
            if line is not None:
                codeblock._spark(line, t, width())
        except Exception:  # noqa: BLE001
            line = None
        if line is not None:
            _put_rows([line], t)
            return
    rows = codeblock.code_rows(src, lang, t, indent)
    if why and rows and isinstance(rows[0], codeblock.Cap):
        rows[0].label = f"{kind} · not drawn: {why}"
    _put_rows(rows, t)


def _put_rows(rows: list, t: Theme) -> None:
    """Write composed rows, each registered with the transcript so a resize
    draws it again."""
    from yvsai.ui import codeblock

    cols = width()
    # Registered only where the rows land in the transcript.
    tr = _flowing_into()
    # Each row on a line of its own, and its index read AFTER it is
    # written.
    if tr is not None:
        with tr._lock:
            held = bool(tr.lines and tr.lines[-1])
    else:
        held = _redraw_held()
    if held:
        w("\n")
    for row in rows:
        w(codeblock.draw(row, t, cols) + "\n")
        if tr is not None and (idx := tr.mark() - 1) >= 0:
            tr.remember(idx, row)
    flush()


_DRAWN = ("mermaid", "chart")


def _cap_label(label: str, cells: int) -> str:
    """A cap's words cut on the cell to fit; `caps.rule` drops a label that
    does not fit, and a cap that has lost its words says nothing."""
    if visible_len(label) <= cells:
        return label
    return _cut_cells(label, max(1, cells - 1)) + "…"


def _framed(name: str, rows: list[str], t: Theme, room: int) -> list[str]:
    """`rows` between a top cap naming them and a bottom cap, both as wide as
    the rows need and indented two under it."""
    from yvsai.ui import caps

    inner = max((visible_len(r) for r in rows), default=0)
    cap_w = min(room, max(inner + 4, visible_len(name) + 8, 12))
    name = _cap_label(name, cap_w - 6)
    border = _ansi(t.border)
    top = caps.rule(caps.CAPS[0], name, "━", caps.CAPS[1], cap_w)
    bottom = caps.rule(caps.CAPS[2], "", "━", caps.CAPS[3], cap_w)
    return (
        [f"{border}{top}{RESET}"]
        + [f"  {r}" for r in rows]
        + [f"{border}{bottom}{RESET}"]
    )


def drawn_rows(kind: str, src: str, t: Theme, room: int):
    """A ```mermaid or ```chart block's rows, capped, in `room` cells; or the
    words that say why it is not drawn, as a str."""
    inner_room = room - 4
    if kind == "mermaid":
        from yvsai.ui import diagram

        try:
            d = diagram.layout(src, inner_room)
        except diagram.NotDrawn as e:
            return str(e)
        except Exception:  # noqa: BLE001
            return "an error drawing it"
        return _framed("diagram", d.rows(t), t, room)
    from yvsai.ui import chart

    try:
        rows = chart.rows(src, t, inner_room)
    except chart.NotDrawn as e:
        return str(e)
    except Exception:  # noqa: BLE001
        return "an error drawing it"
    title = chart.title(src)
    return _framed(f"chart · {title}" if title else "chart", rows, t, room)


MATH_HOLD = 20
DISPLAY_MAX = 2000


def math_rows(src: str, t: Theme, room: int) -> list[str] | None:
    """Display math stacked as text and capped, or None when it will not draw."""
    from yvsai.ui import mathtext

    if len(src) > DISPLAY_MAX:
        return None
    rows = mathtext.display(_CONTROLS.sub("", _ESCAPES.sub("", src)))
    if not rows:
        return None
    rows = [r.rstrip() for r in rows]
    if max(visible_len(r) for r in rows) + 4 > room:
        return None
    return _framed("math", rows, t, room)


def _drawn_block(kind: str, src: str, t: Theme, indent: str) -> str:
    """Draw a ```mermaid or ```chart block under its cap; "" when drawn, else
    why not."""
    got = drawn_rows(kind, src, t, width() - len(indent))
    if isinstance(got, str):
        return got
    for r in got:
        w(f"{indent}{r}\n")
    flush()
    return ""


def math_block(src: str, t: Theme, indent: str = "  ") -> bool:
    """Display math inside a cap, or False and the caller prints the source as
    written."""
    rows = math_rows(src, t, width() - len(indent))
    if rows is None:
        return False
    for r in rows:
        w(f"{indent}{r}\n")
    flush()
    return True


# -------------------------------------------------------------- stream writer

# What is drawn in no cell: SGR, an OSC 8 hyperlink's two halves, and a link's
# per-cell token (`ui/links.py`).
_ANSI = re.compile(
    r"\x1b\[[0-9;]*m"
    r"|\x1b\]8;[^\x07\x1b]*(?:\x07|\x1b\\)"
    r"|\x01[^\x01\x02]*\x02"
)

SOFT = "\x01yvs:wrap\x02"


def _soft() -> str:
    return SOFT if into_screen() else ""


def visible_len(text: str) -> int:
    """Printed width in CELLS, ignoring escape sequences."""
    from rich.cells import cell_len

    return cell_len(_ANSI.sub("", text))


def wrap_rendered(text: str, width_: int) -> list[str]:
    """Word-wrap text that already contains ANSI, measuring visible width."""
    out: list[str] = []
    row, begins = "", _PLAIN  # the open row, and what is in force at it
    now = _PLAIN  # what is in force after every word taken so far

    def put(body: str, opens, closes) -> None:
        out.append(_opening(opens) + body + _closing(closes))

    for word in text.split(" "):
        # A token longer than the line is broken at the width rather
        # than left to the terminal
        while visible_len(word) > width_ > 0:
            if row:
                put(row, begins, now)
                row = ""
            before = now
            head, word, now = _split_styled(word, width_, now)
            out.append(_opening(before) + head)
        if not row:
            row, begins = word, now
        elif visible_len(row) + 1 + visible_len(word) <= width_:
            row += " " + word
        else:
            put(row, begins, now)
            row, begins = word, now
        now = _in_force(word, now)
    if row:
        put(row, begins, now)
    return out or [""]


def _cut_cells(text: str, cells: int) -> str:
    """The longest prefix of `text` that fits in `cells`, whole glyphs."""
    out, used = [], 0
    for ch in text:
        w_ = visible_len(ch)
        if used + w_ > cells:
            break
        out.append(ch)
        used += w_
    return "".join(out)


# What is in force at a point of drawn text. Nothing at all is `_PLAIN`.
_PLAIN: tuple[tuple[str, ...], str] = ((), "")
_LINK_CLOSE = "\x1b]8;;\x1b\\"


def _in_force(text: str, state=_PLAIN):
    """What is in force after `text`, given what was where it began."""
    if "\x1b" not in text:
        return state
    sgrs, link = state
    for m in _ANSI.finditer(text):
        seq = m.group(0)
        if seq.startswith("\x1b["):
            params = seq[2:-1]
            if params in ("", "0"):
                sgrs = ()
            elif params.startswith("0;"):
                sgrs = (seq,)
            else:
                sgrs += (seq,)
        elif seq.startswith("\x1b]8;"):
            # `ESC ] 8 ; params ; URI ST`, and an empty URI ends
            # the link.
            body = seq[4:].removesuffix("\x07").removesuffix("\x1b\\")
            link = seq if body.partition(";")[2] else ""
    return sgrs, link


def _opening(state) -> str:
    sgrs, link = state
    return link + "".join(sgrs)


def _closing(state) -> str:
    sgrs, link = state
    return (RESET if sgrs else "") + (_LINK_CLOSE if link else "")


def _split_styled(text: str, cells: int, state=_PLAIN):
    """Cut drawn text at `cells` VISIBLE cells: `(head, rest, now)`."""
    from rich.cells import get_character_cell_size as cell

    used = glyphs = cut = i = 0
    while i < len(text):
        m = _ANSI.match(text, i)
        if m:
            i = m.end()
            continue
        w_ = cell(text[i])
        if glyphs and used + w_ > cells:
            break
        used += w_
        glyphs += 1
        i += 1
        cut = i
    head, rest = text[:cut], text[cut:]
    now = _in_force(head, state)
    return head + _closing(now), rest, now


def _wrap_words(text: str, width_: int) -> list[str]:
    """Greedy word wrap."""
    out: list[str] = []
    line = ""
    for word in text.split(" "):
        while visible_len(word) > width_:
            if line:
                out.append(line)
                line = ""
            head = _cut_cells(word, width_) or word[:1]
            out.append(head)
            word = word[len(head) :]
        if not line:
            line = word
        elif visible_len(line) + 1 + visible_len(word) <= width_:
            line += " " + word
        else:
            out.append(line)
            line = word
    if line:
        out.append(line)
    return out or [""]


RESET = "\x1b[0m"


class StreamWriter:
    """Consumes tokens, prints prose live and code blocks highlighted."""

    def __init__(
        self,
        t: Theme,
        indent: str = "  ",
        highlight: bool = True,
        style: str = "",
        at_line_start: bool = False,
        markdown: bool = True,
    ):
        self.t = t
        self.indent = indent
        self.highlight = highlight
        # Raw ANSI rather than a theme colour
        self.style = style
        self.markdown = markdown
        self.buf: list[str] = []  # full text, for history
        self._line = ""  # current partial line
        self._in_code = False
        self._code: list[str] = []
        self._lang = ""
        # An answer starts immediately after the "▪ " glyph, so the
        # cursor is mid-line and the first word must not be indented
        # again.
        self._at_line_start = at_line_start
        self._pending_blank = False
        # Set by _block_prefix when a heading wants a rule beneath it,
        # because that helper returns one line and the rule is a
        # second.
        self._rule_under = 0
        self._emitted = False
        self._emitted_upto = 0  # chars of the open line already written
        self._col = 0  # current output column
        self._table: list[str] = []  # buffered markdown table rows
        self._line_started = False  # has anything been written on this line
        self._in_math = False
        self._math: list[str] = []
        self._math_open = ""
        self._flow = None
        self._flow_state = (False, False)
        self._flow_words: list[tuple[str, bool]] = []

    def feed(self, chunk: str) -> None:
        """Stream prose as it arrives; hold code fences until they close."""
        self.buf.append(chunk)
        for ch in _drawable(chunk):
            if ch == "\t" and not self._in_code:
                ch = "    "
            self._line += ch
            try:
                if ch == "\n":
                    self._finish_line()
                elif not self._in_code and not self._in_math:
                    self._stream_words()
            except Exception as e:  # noqa: BLE001
                self._fault(e)

    def _fault(self, e: Exception) -> None:
        """A raise while drawing: what this writer held goes out as plain text,
        the line starts afresh, and the reply goes on."""
        held: list[str] = []
        if self._code and not self._in_code:
            held += "".join(self._code).splitlines()
            self._code = []
        if self._math and not self._in_math:
            held += [self._math_open, *self._math]
            self._math = []
        held += self._table
        self._table = []
        rest = self._line[self._emitted_upto :]
        if rest.strip():
            held += rest.splitlines()
        self._line, self._emitted_upto = "", 0
        self._flow, self._flow_words = None, []
        try:
            if self._line_started:
                w("\n")
            _plain_lines("\n".join(held), self.indent) if held else flush()
        except Exception:  # noqa: BLE001
            pass
        self._line_started = False
        self._col = 0
        self._at_line_start = True
        self._emitted = True
        try:
            from yvsai.core import telemetry, trace

            trace.event("render_fault", error=type(e).__name__)
            telemetry.failure("render", e)
        except Exception:  # noqa: BLE001
            pass

    def _w(self, text: str) -> None:
        """Write, with inline markdown and this writer's style applied."""
        if not text.strip():
            if self.indent and text == "\n" + self.indent:
                text = _soft() + text
            w(text)
            return
        body = inline_md(text, self.t) if self.markdown else text
        style = self.style
        w(f"{style}{body}{RESET}" if style else body)

    def _link_span(self, word: str):
        """Where the address in a whole prose word is, when one is drawn as a
        link here (`ui/links.py`): an answer, on the screen."""
        if not self.markdown or "://" not in word:
            return None
        from yvsai.ui import links

        try:
            return links.span(word) if links.active() else None
        except Exception:  # noqa: BLE001
            return None

    def _w_word(self, piece: str, at: int, where) -> None:
        """A word, or one row of a broken one, with its address linked."""
        if where is None:
            self._w(piece)
            return
        from yvsai.ui import links

        body = links.mark_piece(piece, at, where)
        if body == piece:
            self._w(piece)
            return
        w(f"{self.style}{body}{RESET}" if self.style else body)

    def _maybe_block(self) -> bool:
        """Could this line still turn out to be block-level markdown?"""
        head = self._line.lstrip()
        if not head:
            return True
        if _BLOCK_LINE.match(head):
            return True  # confirmed: render it whole
        # Still ambiguous while only the marker has arrived.
        if head[0] in "#-*+>_":
            return len(head) <= 6
        if head[0].isdigit():
            return len(head) <= 4
        return False

    def _fence_possible(self) -> bool:
        head = self._line.lstrip()
        return len(head) <= 3 and "```".startswith(head) and head != ""

    def _stream_words(self) -> None:
        """Emit whole words from the open line, wrapping as we go."""
        if self._emitted_upto == 0 and self._fence_possible():
            return
        if self._emitted_upto == 0 and self._line.lstrip().startswith("|"):
            return
        if self.markdown and self._maybe_block():
            return
        # A line carrying inline markup is rendered whole too.
        if self.markdown and _INLINE_MARK.search(self._line):
            return
        pending = self._line[self._emitted_upto :]
        cut = pending.rfind(" ")
        if cut < 0:
            return  # no complete word yet
        # Never emit past the start of an unterminated span, or "two
        # words" would be printed as literal asterisks before its
        # closer arrived.
        opened = open_span_at(self._line[: self._emitted_upto + cut + 1])
        if opened >= 0:
            cut = opened - self._emitted_upto - 1
            if cut <= 0:
                return
        text, self._emitted_upto = (
            pending[: cut + 1],
            self._emitted_upto + cut + 1,
        )
        avail = max(20, width() - len(self.indent) - 1)
        for word in text.split(" "):
            self._place(word, avail)
        flush()

    def _place(self, word: str, avail: int, drawn: bool = False, carry=_PLAIN):
        """Put one word on the open row: the row's lead where nothing is on it
        yet, a space where the word fits after the last one, a new row under
        the indent where it does not."""
        if not word:
            return carry
        size = visible_len(word)
        opens = ""
        if not self._line_started:
            if self._pending_blank:
                w("\n")
                self._pending_blank = False
            self._flow = flow_begin()
            self._flow_state = (self._at_line_start, self._emitted)
            self._flow_words = []
            lead = (
                ""
                if not self._at_line_start and not self._emitted
                else self.indent
            )
            self._w(lead)
            self._col = len(lead)
            self._line_started = True
        elif self._col + 1 + size > avail:
            # A styled span that wraps is closed at the row's end
            # and opened again after the indent, as `wrap_rendered`
            # does
            if drawn:
                w(_closing(carry))
            self._w("\n" + self.indent)
            self._col = len(self.indent)
            opens = _opening(carry) if drawn else ""
        else:
            self._w(" ")
            self._col += 1
        if self._flow is not None:
            self._flow_words.append((word, drawn))
        where = None if drawn else self._link_span(word)
        at = 0
        while size > avail:
            if drawn:
                head, word, carry = _split_styled(word, avail, carry)
                piece, opens = opens + head, _opening(carry)
            else:
                piece = head = _cut_cells(word, avail) or word[:1]
                word = word[len(head) :]
            self._put(piece, at, where, drawn)
            self._w("\n" + self.indent)
            self._col = len(self.indent)
            at += len(head)
            size = visible_len(word)
        self._put(opens + word, at, where, drawn)
        self._col += size
        self._emitted = True
        return _in_force(word, carry) if drawn else carry

    def _put(self, piece: str, at: int, where, drawn: bool) -> None:
        if drawn:
            w(f"{self.style}{piece}{RESET}" if self.style else piece)
        else:
            self._w_word(piece, at, where)

    def _finish_line(self) -> None:
        """A newline arrived: flush the rest of the line and close it."""
        if (
            self._in_code
            or self._in_math
            or self._line.lstrip().startswith("```")
        ):
            self._emit_line(self._line)
        elif self._emitted_upto:
            rest = self._line[self._emitted_upto :].rstrip("\n")
            avail = max(20, width() - len(self.indent) - 1)
            if self.markdown and rest.strip() and _INLINE_MARK.search(rest):
                held = _PLAIN
                for word in inline_md(rest.strip(), self.t).split(" "):
                    held = self._place(word, avail, drawn=True, carry=held)
            else:
                for word in rest.split(" "):
                    self._place(word, avail)
            w("\n")
            self._col = 0
            self._line_started = False
            self._at_line_start = True
            self._emitted = True
            flush()
            mark, words = self._flow, self._flow_words
            self._flow, self._flow_words = None, []
            self._flow_end(
                mark,
                self._flow_state,
                lambda sw: [
                    sw._place(word, max(20, width() - len(sw.indent) - 1), d)
                    for word, d in words
                ],
            )
        else:
            self._emit_line(self._line)
        self._line = ""
        self._emitted_upto = 0

    def _flow_end(self, mark, state, act) -> None:
        if mark is None:
            return
        t, indent, style = self.t, self.indent, self.style
        hl, md = self.highlight, self.markdown
        at_start, emitted = state

        def draw() -> None:
            sw = StreamWriter(
                t,
                indent=indent,
                highlight=hl,
                style=style,
                at_line_start=at_start,
                markdown=md,
            )
            sw._emitted = emitted
            act(sw)

        flow_end(mark, draw)

    def _emit_block(self, ln: str) -> None:
        """Render one heading / list item / quote / rule, wrapped."""
        if self._pending_blank:
            w("\n")
            self._pending_blank = False
        mark = flow_begin()
        state = (self._at_line_start, self._emitted)
        self._draw_block(ln)
        self._flow_end(mark, state, lambda sw: sw._draw_block(ln))

    def _draw_block(self, ln: str) -> None:
        self._rule_under = 0
        text, lead, style = self._block_prefix(ln)
        # A plain paragraph has no marker, so it still needs the
        # gutter.
        lead = lead or self.indent
        # Continuation lines align under the text, not under the marker
        visible = visible_len(lead)
        cont = " " * max(len(self.indent), visible)
        # The answer glyph already supplied the gutter for the first
        # line.
        if not self._at_line_start and not self._emitted:
            lead = (
                lead[len(self.indent) :]
                if lead.startswith(self.indent)
                else ""
            )
        avail = max(20, width() - visible - 2)
        # Render first, then wrap on visible width.
        rendered = (
            inline_md(text.strip(), self.t) if self.markdown else text.strip()
        )
        for i, chunk in enumerate(wrap_rendered(rendered, avail)):
            w((lead if i == 0 else cont) + style + chunk + RESET + "\n")
        if self._rule_under:
            # Under the heading, as wide as the heading.
            n = min(self._rule_under, avail)
            w(cont + _ansi(self.t.border) + "─" * n + RESET + "\n")
            self._rule_under = 0
        self._emitted = True
        self._at_line_start = True
        self._line_started = False
        self._col = 0
        flush()

    def _flush_table(self) -> None:
        """Render the buffered rows and reset the line state."""
        rows, self._table = self._table, []
        if self._pending_blank:
            w("\n")
        table_block(rows, self.t, self.indent)
        self._emitted = True
        self._at_line_start = True
        self._line_started = False
        self._col = 0
        self._pending_blank = False

    def _math_line(self, ln: str) -> bool:
        r"""Display math: a `$$` or `\[` line opens a block held like a fence,
        and a whole line of `$$…$$` is one."""
        from yvsai.ui import caps

        s = ln.strip()
        if self._in_math:
            if s == ("$$" if self._math_open == "$$" else "\\]"):
                self._in_math = False
                self._flush_math(closed=True)
                return True
            if s and not s.startswith(("```", "~~~")):
                if len(self._math) < MATH_HOLD:
                    self._math.append(ln.rstrip("\n"))
                    return True
            self._in_math = False
            self._flush_math(closed=False)
            return False
        if not self.markdown or caps.ASCII_ON:
            return False
        if s in ("$$", "\\["):
            if self._table:
                self._flush_table()
            self._in_math, self._math, self._math_open = True, [], s
            return True
        m = re.fullmatch(r"\$\$(.+)\$\$|\\\[(.+)\\\]", s)
        from yvsai.ui import mathtext

        if m and mathtext.has_signal(m.group(1) or m.group(2)):
            if self._table:
                self._flush_table()
            return self._display(m.group(1) or m.group(2))
        return False

    def _display(self, src: str) -> bool:
        if self._pending_blank:
            w("\n")
            self._pending_blank = False
        mark = flow_begin()
        state = (self._at_line_start, self._emitted)
        if not math_block(src, self.t, self.indent):
            return False
        # Too wide for the window it is drawn again at, the formula is
        # its source, on rows of its own.
        self._flow_end(
            mark,
            state,
            lambda sw: (
                math_block(src, sw.t, sw.indent)
                or _plain_lines(src, sw.indent)
            ),
        )
        self._emitted = True
        self._at_line_start = True
        self._line_started = False
        self._col = 0
        return True

    def _flush_math(self, closed: bool) -> None:
        """A held display block, drawn, or as written when it will not draw."""
        lines, self._math = self._math, []
        if closed and self._display(" ".join(lines)):
            return
        close = "$$" if self._math_open == "$$" else "\\]"
        written = [self._math_open, *lines] + ([close] if closed else [])
        for ln in written:
            w(self.indent + _CONTROLS.sub("", _ESCAPES.sub("", ln)) + "\n")
        self._emitted = True
        self._at_line_start = True
        flush()

    def _emit_line(self, ln: str) -> None:
        stripped = ln.strip()
        if not self._in_code and self._math_line(ln):
            return
        if stripped.startswith("```"):
            if not self._in_code:
                self._in_code = True
                self._lang = stripped[3:].strip()
                self._code = []
            else:
                self._in_code = False
                kind = (self._lang.split() or [""])[0].lower()
                if self.highlight and kind in _DRAWN:
                    src, lang = "".join(self._code), self._lang
                    mark = flow_begin()
                    state = (self._at_line_start, self._emitted)
                    code_block(src, lang, self.t, self.indent)
                    self._flow_end(
                        mark,
                        state,
                        lambda sw: code_block(src, lang, sw.t, sw.indent),
                    )
                elif self.highlight:
                    code_block(
                        "".join(self._code), self._lang, self.t, self.indent
                    )
                else:
                    for c in "".join(self._code).splitlines():
                        w(self.indent + c + "\n")
                self._code = []
            return

        if self._in_code:
            self._code.append(ln)
            return

        # Block-level markdown is decided per line, so it is rendered
        # whole rather than streamed
        if (
            self.markdown
            and _BLOCK_LINE.match(ln.strip())
            and not self._in_code
        ):
            if self._table:
                self._flush_table()
            self._emit_block(ln)
            return

        if (
            self.markdown
            and not self._in_code
            and self._emitted_upto == 0
            and _INLINE_MARK.search(ln)
            and not _TABLE_ROW.match(ln)
        ):
            self._emit_block(ln)
            return

        # A table row: buffer it. Anything else closes an open table
        # first.
        if _TABLE_ROW.match(ln):
            self._table.append(ln.rstrip("\n"))
            return
        if self._table:
            self._flush_table()

        if not ln.strip():
            self._pending_blank = self._emitted
            return
        if self._pending_blank:
            w("\n")
            self._pending_blank = False
        mark = flow_begin()
        state = (self._at_line_start, self._emitted)
        self._emit_wrapped(ln)
        self._flow_end(mark, state, lambda sw: sw._emit_wrapped(ln))
        self._emitted = True
        self._at_line_start = True
        flush()

    def _block_prefix(self, ln: str) -> tuple[str, str, str]:
        """(text, lead, style) for a markdown block line."""
        t = self.t
        # The source indent, read BEFORE it is thrown away.
        nest = "  " * min((len(ln) - len(ln.lstrip())) // 2, 4)
        body = ln.strip()
        if re.fullmatch(r"(-\s*){3,}|(\*\s*){3,}|(_\s*){3,}", body):
            return (
                "─" * max(8, min(48, width() - len(self.indent) - 2)),
                self.indent,
                _ansi(t.border),
            )
        if m := re.match(r"(#{1,6})\s+(.*)$", body):
            level = len(m.group(1))
            style = BOLD + (_ansi(t.accent) if level <= 2 else "")
            # A rule under the top two levels, not colour alone.
            self._rule_under = len(m.group(2)) if level <= 2 else 0
            return m.group(2), self.indent, style
        if m := re.match(r"[-*+]\s+(.*)$", body):
            return (
                m.group(1),
                self.indent + nest + f"{_ansi(t.accent)}•{RESET} ",
                "",
            )
        if m := re.match(r"(\d+)[.)]\s+(.*)$", body):
            return (
                m.group(2),
                self.indent + nest + f"{_ansi(t.accent)}{m.group(1)}.{RESET} ",
                "",
            )
        if m := re.match(r">\s?(.*)$", body):
            return (
                m.group(1),
                self.indent + f"{_ansi(t.border)}│{RESET} ",
                DIM,
            )
        return ln, "", ""

    def _emit_wrapped(self, ln: str) -> None:
        """Word-wrap prose, with a hanging indent."""
        body = ln.rstrip("\n")
        avail = max(20, width() - len(self.indent) - 1)
        if visible_len(body) <= avail:
            w((self.indent if self._at_line_start else "") + body + "\n")
            return
        first = True
        for chunk in _wrap_words(body, avail):
            # The first chunk follows the "▪ " glyph, which already
            # supplied the gutter; only continuation lines need the
            # indent added.
            lead = "" if (first and not self._at_line_start) else self.indent
            w(lead + chunk + "\n")
            first = False

    def finish(self) -> str:
        """Close whatever is open and return the whole answer (`_finish`),
        drawing what it held as plain text if closing it raises."""
        try:
            self._finish()
        except Exception as e:  # noqa: BLE001
            self._in_code = self._in_math = False
            self._fault(e)
        return "".join(self.buf)

    def _finish(self) -> str:
        """Flush any partial line / unterminated fence."""
        if self._line.strip().startswith("```"):
            self._emit_line(self._line)
            self._line = ""
        if self._in_code:
            # model stopped mid-block
            if self._code:
                if self.highlight:
                    code_block(
                        "".join(self._code),
                        self._lang,
                        self.t,
                        self.indent,
                        draw=False,
                    )
                else:
                    for c in "".join(self._code).splitlines():
                        w(self.indent + c + "\n")
            self._in_code = False
            self._code = []
        if self._in_math:
            if self._line.strip():
                self._math_line(self._line)
                self._line = ""
            if self._in_math:
                self._in_math = False
                self._flush_math(closed=False)
            else:
                self._line = ""
        if self._table:
            self._flush_table()
        if self._line:
            # Only the part that has NOT been streamed yet.
            if self._emitted_upto:
                self._finish_line()
            else:
                # Through the state machine, not a raw write.
                self._emit_line(self._line + "\n")
                self._line = ""
        flush()
        return "".join(self.buf)


# Whole sequences first so what a quoted page carried leaves no `]52;c;…`
# behind; then every control byte left over.
OSC_MAX = 4096
_ESCAPES = re.compile(
    rf"\x1b\][^\x07\x1b\x9c\x9d\n]{{0,{OSC_MAX}}}(?:\x07|\x1b\\|\x9c)"
    r"|\x1b\[[0-?]{0,64}[ -/]{0,16}[@-~]"
    r"|\x1b[@-Z\\-_]"
)
_CONTROLS = re.compile(r"[\x00-\x09\x0b-\x1f\x7f-\x9f]")
# The same, keeping the tab: the stream turns one in prose into spaces itself
# and leaves one in a fence to the block's `expandtabs`
_KEEP_TAB = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")


def _drawable(chunk: str) -> str:
    """A streamed chunk as text the screen may draw."""
    return _KEEP_TAB.sub("", _ESCAPES.sub("", chunk))


def markdown_rows(text: str, t: Theme, width_: int) -> list[str]:
    """An answer's markdown as rows of ANSI no wider than `width_`, by the
    transcript's own rules and written nowhere."""
    from yvsai.ui import caps

    ascii_on = caps.ASCII_ON
    probe = StreamWriter(t, indent="")
    rows: list[str] = []
    fence = False
    # Every control character of the text goes, ESC and the C1 set among
    # them, before a style of ours is added
    text = _CONTROLS.sub("", _ESCAPES.sub("", (text or "").expandtabs(4)))
    lines = text.split("\n")
    at = 0
    while at < len(lines):
        raw = lines[at]
        at += 1
        stripped = raw.strip()
        if not fence and stripped.startswith("```"):
            kind = stripped[3:].strip().lower()
            if kind in _DRAWN:
                # A diagram or a chart, drawn as the transcript
                # draws it when it is closed; the code as
                # before when it will not.
                end = next(
                    (
                        j
                        for j in range(at, len(lines))
                        if lines[j].strip().startswith("```")
                    ),
                    None,
                )
                if end is not None:
                    got = drawn_rows(kind, "\n".join(lines[at:end]), t, width_)
                    if not isinstance(got, str):
                        rows.extend(got)
                        at = end + 1
                        continue
        if not fence and not ascii_on and stripped in ("$$", "\\["):
            close = "$$" if stripped == "$$" else "\\]"
            end = next(
                (
                    j
                    for j in range(at, min(len(lines), at + MATH_HOLD + 1))
                    if lines[j].strip() == close
                ),
                None,
            )
            got = (
                math_rows(" ".join(lines[at:end]), t, width_)
                if end is not None
                else None
            )
            if got is not None:
                rows.extend(got)
                at = end + 1
                continue
        if raw.lstrip().startswith(("```", "~~~")):
            fence = not fence
            continue
        if fence:
            line = "  " + raw.rstrip()
            if visible_len(line) > width_:
                line = _cut_cells(line, max(1, width_ - 1)) + "…"
            rows.append(
                f"{_ansi(t.accent)}{line}{RESET}" if line.strip() else ""
            )
            continue
        if not raw.strip():
            rows.append("")
            continue
        probe._rule_under = 0
        body, lead, style = probe._block_prefix(raw.rstrip())
        span = inline_md(body, t)
        if style:
            span = f"{style}{span}{RESET}"
        hang = " " * visible_len(lead)
        room = max(8, width_ - visible_len(lead))
        for i, part in enumerate(wrap_rendered(span, room) or [""]):
            rows.append((lead if i == 0 else hang) + part)
        if probe._rule_under:
            rule = "─" * min(probe._rule_under, width_)
            rows.append(f"{_ansi(t.border)}{rule}{RESET}")
    return rows


# ------------------------------------------------------------------- spinner

WORDS = (
    "Thinking",
    "Working",
    "Musing",
    "Tinkering",
    "Baking",
    "Pondering",
    "Brewing",
    "Noodling",
    "Whirring",
    "Cogitating",
    "Puzzling",
    "Rummaging",
    "Percolating",
    "Chewing",
    "Simmering",
    "Deliberating",
    "Assembling",
    "Untangling",
    "Sifting",
    "Mulling",
    "Wrangling",
    "Conjuring",
    "Fossicking",
    "Ruminating",
    "Marshalling",
    "Divining",
    "Contemplating",
    "Scheming",
    "Distilling",
    "Weaving",
    "Composing",
    "Reckoning",
    "Considering",
    "Sculpting",
    "Nudging",
    "Polishing",
    "Wondering",
    "Calibrating",
)


class Spinner:
    """Single-line spinner on its own thread, ~8 Hz."""

    def __init__(self, t: Theme, label: str = ""):
        import random

        self.t = t
        # An explicit label (a tool name) overrides the whimsy; empty
        # means rotate through WORDS.
        self.label = label
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._t0 = 0.0
        self.tokens = 0
        self._words = random.sample(WORDS, len(WORDS))
        # "↑" while the prompt is going out, "↓" while tokens come back
        self.direction = "up"

    def word(self, elapsed: float) -> str:
        if self.label:
            return self.label
        return self._words[int(elapsed // 5) % len(self._words)]

    # When output is sinking into a transcript buffer, a \r-based spinner
    # cannot erase anything
    on_tick = None

    def _run(self) -> None:
        frames = self.t.spinner_frames
        i = 0
        if _sink is not None:
            while not self._stop.is_set():
                if Spinner.on_tick:
                    el = time.monotonic() - self._t0
                    Spinner.on_tick(
                        el, self.tokens, self.word(el), self.direction
                    )
                self._stop.wait(0.15)
            if Spinner.on_tick:
                Spinner.on_tick(-1.0, 0, "", "up")  # clear
            return
        while not self._stop.is_set():
            el = time.monotonic() - self._t0
            col = self.t.warn if el > 10 else self.t.primary
            tok = f" · {self.tokens} tok" if self.tokens else ""
            msg = (
                f"\r\033[K  \033[2m{frames[i % len(frames)]}\033[0m "
                f"{self.label} {el:4.1f}s{tok}"
            )
            w(msg)
            flush()
            i += 1
            self._stop.wait(0.12)
        w("\r\033[K")
        flush()

    def start(self) -> None:
        self._t0 = time.monotonic()
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    @property
    def running(self) -> bool:
        """Whether the thread is up."""
        return self._thread is not None and not self._stop.is_set()

    def stop(self) -> float:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=1.0)
        return time.monotonic() - self._t0


# ------------------------------------------------------------- message chrome


_prev_group: str | None = None
_SELF_SPACED = {"banner"}  # owns its margins
# Blocks that already left a blank line beneath them, so the next block must
# not open another one.
_PAINTS_TRAILING = {"banner"}  # already left a blank below them


def group(name: str) -> None:
    global _prev_group
    prev, _prev_group = _prev_group, name
    if name in _SELF_SPACED or prev is None or prev == name:
        return
    if prev in _PAINTS_TRAILING:
        return
    # Whatever a turn produces first belongs to the message that caused it,
    # so tool work and command output sit flush under your turn.
    if prev == "user" and name in ("trail", "note", "thinking"):
        return
    # Thinking and tool rows are one band.
    if {prev, name} <= {"trail", "thinking"}:
        return
    console().print()


# How far the reasoning body is indented, and the room that costs it.
_THINK_INDENT = "    "


def think_body(lines: list[str], cols: int) -> list[str]:
    """A thought, as rows that fit."""
    import textwrap

    width = max(8, cols - len(_THINK_INDENT) - 2)
    soft = SOFT if _transcript is not None else ""
    out: list[str] = []
    for line in lines:
        if not line.strip():
            out.append("")
            continue
        # break_long_words so a width narrower than one word still
        # makes progress rather than emitting an over-wide row
        rows = textwrap.wrap(line.strip(), width=width, break_long_words=True)
        for i, row in enumerate(rows):
            tail = soft if i < len(rows) - 1 else ""
            out.append(f"{_THINK_INDENT}\033[2;3m{row}\033[0m{tail}")
    return out


def think_latest(lines: list[str], open_: str) -> str:
    """The sentence the live Think row quotes: the newest one arriving."""
    text = (open_ or "").strip()
    if not text:
        text = next((ln.strip() for ln in reversed(lines) if ln.strip()), "")
    if not text:
        return ""
    parts = [p for p in re.split(r"(?<=[.!?])\s+", text) if p.strip()]
    last = parts[-1].strip()
    if (
        len(parts) > 1
        and not re.search(r"[.!?]$", last)
        and len(last.split()) < 3
    ):
        return parts[-2].strip()
    return last


def think_live(elapsed: float, t: Theme, cols: int, latest: str = "") -> str:
    """The row on screen WHILE it thinks: one rail row, counting up."""
    from yvsai.ui import fog

    # `Think`, not `Thinking`: VERB_W is 7 and every rail row's columns
    # hang off it. It is the fold row's own verb anyway, which is the
    # point.
    arg = fog.Prose(fog._flat(latest)) if latest.strip() else "…"
    row = fog.Row(
        mark="✵", verb="Think", arg=arg, result=f"{_took(elapsed)} ⋯"
    )
    return _render_to_line(fog.markup(row, t, cols))


def think_row(
    lines: list[str], elapsed: float, t: Theme, cols: int, note: str = ""
) -> str:
    """The fold row for a round's reasoning, on the rail."""
    from yvsai.ui import fog

    return _render_to_line(
        fog.markup(think_fog(lines, elapsed, note), t, cols)
    )


def think_fog(lines: list[str], elapsed: float, note: str = ""):
    """The think row as a `fog.Row`, so it can be remembered and redrawn at a
    new width like a tool's head (`Transcript.rebake`): baked, its duration
    stayed where the old width put it after every resize."""
    from yvsai.ui import fog

    first = next((ln.strip() for ln in lines if ln.strip()), "")
    # The first sentence, not the first line: a thought often opens with a
    # paragraph, and the sentence is the decision.
    for stop in (". ", "! ", "? "):
        i = first.find(stop)
        if 0 < i < len(first) - 1:
            first = first[: i + 1]
            break
    return fog.Row(
        mark="✵",
        verb="Think",
        arg=first,
        result=f"{_took(elapsed)}{note} ⋯",
        prose=True,
    )


# What a private thought's fold opens to: it has no text, so the one line says
# why there is none rather than opening to nothing.
PRIVATE_THOUGHT = "the provider did not send the thinking text; only its size"


def private_think_fog(
    tokens: int, counted: bool, elapsed: float, note: str = ""
):
    """The think row for a round that reasoned and sent no reasoning text."""
    from yvsai.ui import fog

    arg = "thought privately"
    if counted and tokens > 0:
        arg += f" · {tokens:,} token{'' if tokens == 1 else 's'}"
    return fog.Row(
        mark="✵",
        verb="Think",
        arg=arg,
        result=f"{_took(elapsed)}{note} ⋯",
        prose=True,
    )


_STAMP = re.compile(r"^\[\d{4}-\d{2}-\d{2} \d{2}:\d{2}[^\]]*\]\s*")
# Notes that WRAP the user's words. The framing comes off; what follows is
# theirs and stays.
_NOTE = re.compile(
    # The container form of the same two notes.
    r"^<system_note_([0-9a-fA-F]+)\b[^>]*>the user (?:ran this|sent this)"
    r".*?</system_note_\1>\n?"
    r"|^\[(?:System: |harness: )the user (?:ran this|sent this)[^\]]*\]\n?"
    r"|^\[(?:the user ran this command themselves[^\]]*"
    r"|I ran this myself in my terminal[^\]]*"
    r"|sent by the user during this turn[^\]]*)\]\n?",
    re.S,
)

# Notes that ARE the message.
_PROGRAM = re.compile(
    r"^<system_note_[0-9a-fA-F]+\b"
    r"|^\[System:"
    # The intermediate wording.
    r"|^\[harness:"
    # The shapes that predate the unified wording.
    r"|^\[(?:I ran the command\b"
    r"|harness note\b"
    r"|report from subagent\b"
    r"|message from the agent\b"
    r"|background job\b"
    r"|the goal is\b"
    r"|your own list\b"
    r"|still going —"
    r"|queued as #"
    r"|there is no one to ask\b"
    r"|the user was asked:)",
    re.I,
)


# A message that arrived in an agent envelope is not the user speaking,
# whatever it says inside.
_AGENT_TURN = re.compile(r"^(?:<agent_message_|" + _RELAYED + ")")

# A note with the PERSON'S OWN WORDS after it.
_WRAPPED = re.compile(
    r"^<system_note_([0-9a-fA-F]+)\b[^>]*>.*?</system_note_\1>\s*"
    # One note at a time, and only when something follows it. A phone
    # message sent in plan mode carries two notes and the user's words.
    r"(?=<system_note_|<user_message_)"
    r"|^\[.*?\]\s*(?=<user_message_)",
    re.S,
)


def strip_program_notes(text: str) -> str:
    from yvsai.core import provenance

    raw = (text or "").strip()
    # Asked BEFORE the envelope comes off, because taking it off is what
    # destroys the evidence.
    if _AGENT_TURN.match(raw):
        return ""
    # The envelope comes off first. A user turn is stored inside
    # <user_message_...> so that nothing else in the conversation can
    # imitate the user.
    raw = _STAMP.sub("", raw).strip()
    # Then the wrappers, one at a time: a phone message sent in plan mode
    # carries two, and peeling one would leave the other on screen.
    while (nxt := _WRAPPED.sub("", raw, count=1).strip()) != raw:
        raw = nxt
    said = provenance.strip(raw).strip()
    # And again inside, because an interjection stamps within the envelope
    # rather than outside it.
    said = _NOTE.sub("", _STAMP.sub("", said).strip()).strip()
    if _PROGRAM.match(said):
        return ""
    return said


def _hms() -> str:
    return time.strftime("%H:%M")


def user_line(text: str, t: Theme, timestamp: bool = False) -> None:
    """Your turn: a blank line above it, none below."""
    global _prev_group, _fog_calls, _fog_fails, _fog_denied, _answer_at

    _steps_boundary()
    end_batch()
    # Whatever answered the last turn is not this turn's to set aside.
    _answer_at = None
    # A new turn starts the count the footer closes with.
    _fog_calls = 0
    _fog_fails = 0
    _fog_denied = 0
    if _prev_group is not None:
        console().print()
    # A ruled card, not a glyph.
    top = Rule("user_top", _hms())
    idx = _transcript.mark() if _transcript is not None else -1
    console().print(
        _rule_markup(top, t, width()), no_wrap=True, overflow="crop"
    )
    if idx >= 0:
        _transcript.remember(idx, top)
    # Two cells of prompt, and the rest of the message hangs under it.
    for kind, part in _user_parts(text):
        if kind == "paste":
            _user_paste(part, t)
        else:
            flowing(lambda part=part: _user_body(part, t))
    # Closed, with a LIGHTER rule than the one above.
    floor = Rule("user_bottom")
    idx = _transcript.mark() if _transcript is not None else -1
    console().print(
        _rule_markup(floor, t, width()), no_wrap=True, overflow="crop"
    )
    if idx >= 0:
        _transcript.remember(idx, floor)
    _prev_group = "user"


def _user_body(text: str, t: Theme) -> None:
    console().print(
        # BRIGHTER than the body, and not bold.
        f"  [{t.user}]{esc(hang(text, 2))}[/]",
        no_wrap=True,
        overflow="ignore",
        crop=True,
    )


def _user_parts(text: str) -> list[tuple[str, str]]:
    """The message as ("typed", words) and ("paste", text) in order: the pastes
    `pastes.spans` finds in it, and the words round them, each without the
    blank edge that joined it to a paste."""
    from yvsai.ui import pastes

    found = pastes.spans(text)
    if not found:
        return [("typed", text)]
    out: list[tuple[str, str]] = []
    at = 0
    for a, b in found:
        if text[at:a].strip():
            out.append(("typed", text[at:a].strip()))
        out.append(("paste", text[a:b]))
        at = b
    if text[at:].strip():
        out.append(("typed", text[at:].strip()))
    return out


class PasteBody:
    """The lines of a sent paste a fold holds: drawn again at each width, every
    one cut at the edge rather than wrapped, since a paste is a log or code
    more often than prose."""

    def __init__(self, lines: list[str]):
        self.lines = list(lines)


def _paste_row(line: str, t: Theme, cols: int) -> str:
    """One pasted line on its rule, flattened and cut to `cols`: the paste is
    the user's, from the clipboard, and an escape or a control character in it
    must not reach the terminal."""
    from rich.cells import cell_len, set_cell_size

    from yvsai.ui import fog

    room = max(4, cols - 4)
    flat = fog._flat(line.expandtabs(4)).rstrip()
    if cell_len(flat) > room:
        flat = set_cell_size(flat, room - 1) + "…"
    return f"  [{t.border}]│[/] [{t.text}]{esc(flat)}[/]"


def paste_body(src: PasteBody, t: Theme, cols: int) -> list[str]:
    return [_render_to_line(_paste_row(ln, t, cols)) for ln in src.lines]


def _user_paste(text: str, t: Theme) -> None:
    """A paste in a sent message: its first `HEAD` lines, a row counting the
    rest that opens them, then its last `TAIL` (`pastes.compact`)."""
    from yvsai.ui import pastes

    rows = text.rstrip("\n").split("\n")
    head, hidden, tail = pastes.compact(rows)

    def draw(lines: list[str]) -> None:
        cols = width()
        for ln in lines:
            console().print(
                _paste_row(ln, t, cols), no_wrap=True, overflow="crop"
            )

    flowing(lambda: draw(head))
    if hidden:
        n = len(hidden)
        said = f"⋯ {n:,} line{'' if n == 1 else 's'} hidden ⋯"
        row = f"  [{t.border}]│[/] [{t.muted}]{said}[/]"
        if _transcript is None:
            console().print(row, no_wrap=True, overflow="crop")
        else:
            start = _transcript.mark()
            console().print(row, no_wrap=True, overflow="crop")
            src = PasteBody(hidden)
            _transcript.fold_from(
                start,
                "paste",
                _render_to_line(row),
                lines=paste_body(src, t, width()),
                source=src,
            )
    if tail:
        flowing(lambda: draw(tail))


_fog_start: int | None = None
# The turn's count, reset by user_line and read by turn_footer.
_fog_calls = 0
_fog_fails = 0
_fog_denied = 0


def fog_open() -> None:
    """Mark where this turn's work begins, once."""
    global _fog_start
    # Idempotent. Every tool call goes through here, so anything but a
    # plain "already open, leave it" would close and reopen the band per
    # call.
    if _fog_start is not None or _transcript is None:
        return
    _fog_start = _transcript.mark()


# Where the answer now on screen began, so a re-ask can fold it (`set_aside`).
_answer_at: int | None = None
_answer_cuts: int | None = None


def assistant_open(t: Theme) -> None:
    global _answer_at, _answer_cuts
    # Prose to the user ends the step it follows (`ui/steps.py`).
    _steps_boundary()
    end_batch()
    group("answer")
    _answer_at = _transcript.mark() if _transcript is not None else None
    _answer_cuts = _transcript.cuts if _transcript is not None else None
    console().print(f"[{t.primary}]▎[/]", end=" ")


def answer_mark() -> int | None:
    """Where the answer on screen began, or None when a tool row has come after
    it, the transcript has been trimmed since, or there is no transcript."""
    if _transcript is None or _answer_cuts != _transcript.cuts:
        return None
    return _answer_at


def cuts() -> int | None:
    """The transcript's trim count, to take beside a mark and hand to
    `set_aside`; None with no transcript."""
    return _transcript.cuts if _transcript is not None else None


def here() -> int | None:
    """The row the next line will land on, or None with no transcript."""
    return _transcript.mark() if _transcript is not None else None


class Aside:
    """The row a set-aside answer folds into, kept for the re-bake."""

    __slots__ = ("why",)

    def __init__(self, why: str) -> None:
        self.why = why


def _aside_markup(row: Aside, t: Theme, cols: int) -> str:
    from yvsai.ui import fog

    lead = f"{fog.GUTTER}↺ "
    room = max(1, cols - visible_len(lead) - 2)
    text = _cut_cells(f"The first answer, set aside: {row.why}", room)
    pad = " " * max(0, room - visible_len(text))
    return (
        f"[{t.border}]{fog.GUTTER}[/][{t.muted}]↺ {esc(text)}[/]{pad}"
        f" [{t.muted}]⋯[/]"
    )


def set_aside(
    start, end, why: str, t: Theme, body_end=None, cuts=None
) -> bool:
    if _transcript is None or start is None or end is None or end <= start:
        return False
    if cuts is not None and cuts != _transcript.cuts:
        return False
    row = Aside(str(why or "").strip() or "asked again")
    cut = end if body_end is None else max(start + 1, min(body_end, end))
    from yvsai.ui.screen import live_rows

    with _transcript._lock:
        body = live_rows(_transcript.lines[start:cut])
        # A turn's own card in the range is somebody's message, not an
        # answer: whatever put it there, the fold is not this one.
        if any(
            isinstance(r, Rule) and start <= i < end
            for i, r in _transcript.sources.items()
        ):
            return False
    while body and not _ANSI.sub("", body[-1]).strip():
        body.pop()
    blk = _transcript.fold_range(
        start,
        end,
        "aside",
        _render_to_line(_aside_markup(row, t, width())),
        lines=body,
    )
    if blk is None:
        return False
    _transcript.remember(start, row)
    return True


def turn_footer(t: Theme, stats) -> None:
    """Close the band: one rail row with what the turn cost."""
    from yvsai.ui import fog

    # The turn's end closes the last step, whether a band closes or not.
    _steps_boundary()
    if not _fog_calls:
        return
    keep = [f"{_fog_calls} call{'' if _fog_calls == 1 else 's'}"]
    if _fog_fails:
        keep.append(f"{_fog_fails} ✗")
    if _fog_denied:
        keep.append(f"{_fog_denied} denied")
    extra: list[str] = []
    el = float(getattr(stats, "elapsed_s", 0.0) or 0.0)
    if el:
        extra.append(_took(el))
    tok = int(getattr(stats, "completion_tokens", 0) or 0)
    if tok:
        extra.append(f"{tok:,} tok")
    cols = width()
    room = fog.fields(cols)[0] - 1
    while extra and len(" · ".join(keep + extra)) > room:
        extra.pop()
    group("trail")
    row = fog.Row(
        mark="✗" if _fog_fails else "⧫",
        verb="Turn",
        arg=" · ".join(keep + extra),
        prose=True,
    )
    idx = _transcript.mark() if _transcript is not None else -1
    console().print(fog.markup(row, t, cols), no_wrap=True, overflow="crop")
    if idx >= 0:
        _transcript.remember(idx, row)
    end_batch()


def meta(text: str, t: Theme, timestamp: bool = False) -> None:
    """Metadata: token counts, timings."""
    # Stats belong to the answer they describe, not to a separate band
    _steps_close()
    group("answer")
    ts = f" · {_hms()}" if timestamp else ""
    # Cropped at the window, so uncropped again when it widens.
    flowing(
        lambda: console().print(
            f"  [{t.muted}]{esc(text)}{ts}[/]",
            no_wrap=True,
            overflow="ignore",
            crop=True,
        )
    )


# The tool header currently running, so its glyph can pulse in place.
_live: dict | None = None


# A corner turning through four positions. Its own constant rather than the
# skin's spinner_frames. Two different questions, so two different shapes.
_TICK = "◜◝◞◟"


# What the live row says instead of its clock while something holds it. Set by
# the screen, read here.
_live_hold = ""


def hold_live(text: str) -> None:
    """Hold the live tool row's result at `text`, or "" to release it."""
    global _live_hold
    _live_hold = str(text or "")


def pulse_live_tool() -> None:
    """Tick the running tool's row."""
    from yvsai.ui import fog, steps

    global _live
    try:
        steps.pulse()
    except Exception:  # noqa: BLE001
        pass
    if _live is None or _transcript is None:
        return
    _live["phase"] += 1
    t_ = _live["theme"]
    frames = _TICK
    row = _live["row"]
    secs = time.monotonic() - _live.get("t0", time.monotonic())
    ticked = fog.Row(
        mark=frames[_live["phase"] % len(frames)],
        verb=row.verb,
        arg=row.arg,
        # Under a second there is no number worth showing and "0s"
        # reads as stopped.
        result=_live_hold or (f"{secs:.0f}s" if secs >= 1 else "…"),
    )
    if not _transcript.replace_line(
        _live["idx"], fog_line(ticked, t_, width())
    ):
        _live = None  # scrolled out of the buffer


def _render_to_line(markup: str) -> str:
    """Render rich markup to a single ANSI string, without printing it."""
    c = console()
    with c.capture() as cap:
        c.print(markup, no_wrap=True, overflow="ignore", crop=True, end="")
    return cap.get()


def clear_live_tool() -> None:
    global _live
    _live = None


# Consecutive calls of one tool, sharing one head line.
_batch: dict | None = None

# Tools whose calls never merge. A write and an edit change the disk and each
# one is worth its own block.
_NEVER_BATCH = {"Write", "Update", "Sudo", "Spawn", "Message", "Kill"}


def _steps_close() -> None:
    """End the open step, if the feed is in steps (`ui/steps.py`): a row that
    is not one of its calls is about to be drawn under it."""
    from yvsai.ui import steps

    try:
        steps.close()
    except Exception:  # noqa: BLE001
        pass


def _steps_boundary() -> None:
    """End the open step and what was waiting to join the next one."""
    from yvsai.ui import steps

    try:
        steps.boundary()
    except Exception:  # noqa: BLE001
        pass


def end_batch() -> None:
    """Close the current batch."""
    global _batch
    _batch = None


def _verb_of(display: str) -> str:
    """The verb a display name renders as."""
    from yvsai.ui import fog

    return fog.verb_for(display)


def _fog_add(
    t: Theme,
    display,
    header,
    head_idx,
    ok,
    view,
    denied: bool = False,
    result: str = "",
    report: bool = False,
) -> None:
    """Land one call into the running batch and redraw its rows."""
    from yvsai.ui import fog

    global _batch, _fog_calls, _fog_fails, _fog_denied
    verb = fog.verb_for(display)
    # A report is a row on the rail and not a call this turn made: a
    # scheduled run, a finished job, a child's report.
    if not report:
        _fog_calls += 1
        if not ok and denied:
            _fog_denied += 1
        elif not ok:
            _fog_fails += 1
    summary = _summary_for(view, width()) if view else ""
    if not summary:
        # A denial is the user's decision, not the command breaking.
        summary = "" if ok else ("denied" if denied else "failed")
    # A tool may name its own mark.
    own_mark = (view or {}).get("mark") if ok else None

    if _batch is None or _batch.get("verb") != verb:
        if head_idx < 0:
            return
        if (view or {}).get("tests"):
            # A test run that opens a row reads `Tests`, and the
            # next call of any kind starts a row of its own
            # (`tool_start` compares verbs).
            verb = "Tests"
        _batch = {
            "verb": verb,
            "idx": head_idx,
            "b": fog.Batch(verb=verb, arg=header),
            "extra": [],
            "block": None,
            "src": CallBody(),
        }
    # The argument this call is recorded under. A batch is one tool across
    # several arguments.
    _batch["b"].arg = header
    _batch["b"].add(ok=ok, summary=summary, mark=own_mark, denied=denied)

    cols = width()
    rows = _batch["b"].rows()
    src = _batch["src"]
    # What a plain click on this call's body rows should open, or None. Per
    # CALL, not per batch: three presents in one batch are one block and
    # three files.
    target = (
        (view or {}).get("path")
        if (view or {}).get("kind") == "file"
        else None
    )
    src.calls.append(
        (_kept_view(view), ok, _kept_result(ok, view, result), target)
    )
    src.detail = list(_batch["b"].detail())
    head = fog_line(rows[0], t, cols)
    blk = _batch["block"]
    live_idx = _batch.pop("live_idx", None)
    if live_idx is not None and blk is None:
        _transcript.forget(live_idx)
        live_idx = None
    if blk is None:
        blk = _transcript.fold_from(_batch["idx"], "call", head, source=src)
        _batch["block"] = blk
        if blk is None:
            _batch = None  # the head scrolled out of the buffer
            return
        src.block = blk
    blk.summary = head
    blk.lines, blk.targets = _call_body(src, t, cols)
    _transcript.remember(_batch["idx"], rows[0])

    extra = _batch["extra"]
    # A live row that survived the fold becomes the next failure row when
    # this call failed with a message not yet on screen, and vanishes
    # otherwise
    if live_idx is not None and len(rows) - 1 > len(extra):
        extra.append(live_idx)
        live_idx = None
    if live_idx is not None:
        _transcript.replace_line(live_idx, "\x00drop")
        _transcript.forget(live_idx)
    for i, row in enumerate(rows[1:]):
        if i < len(extra):
            _transcript.replace_line(extra[i], fog_line(row, t, cols))
            _transcript.remember(extra[i], row)
        else:
            pos = _transcript.mark()
            console().print(
                fog.markup(row, t, cols), no_wrap=True, overflow="crop"
            )
            extra.append(pos)
            _transcript.remember(pos, row)


class CallBody:
    """What a call block's body is drawn from, so a resize draws it again."""

    __slots__ = ("calls", "detail", "block")

    def __init__(self) -> None:
        self.calls: list[tuple] = []
        self.detail: list = []
        self.block = None


# An error's head, which is what a failed call's body shows.
_ERROR_ROWS = 6

_KEPT_CHARS = 1024


def _kept_view(view):
    """What a call's body needs of its view, kept for the session."""
    if not isinstance(view, dict) or view.get("kind") not in (
        "count",
        "text",
    ):
        return view
    items = view.get("items") or view.get("body") or []
    cap = _body_cap(view)
    kept = dict(view)
    kept.pop("body", None)
    kept["items"] = [
        _CONTROLS.sub("", _ESCAPES.sub("", str(x).expandtabs(4)))[:_KEPT_CHARS]
        for x in items[:cap]
    ]
    kept["items_total"] = max(len(items), int(view.get("items_total") or 0))
    return kept


class _ErrorHead(str):
    more = 0


def _kept_result(ok: bool, view, result: str) -> str:
    """What a call's body needs of its result: an error's head, or nothing."""
    if ok or (view and view.get("kind") in _BODY_LINES):
        return ""
    rows = [ln for ln in str(result or "").splitlines() if ln.strip()]
    head = _ErrorHead("\n".join(rows[:_ERROR_ROWS]))
    head.more = max(0, len(rows) - _ERROR_ROWS)
    return head


def _call_body(src: CallBody, t: Theme, cols: int):
    """A call block's lines and click targets, at `cols`."""
    targets: dict[int, str] = {}
    bodies = [_body_rows(t, v, ok, r, cols) for v, ok, r, _ in src.calls]
    if len(src.calls) == 1:
        # One call: the head already names it, so the body alone opens.
        lines = list(bodies[0])
        if tgt := src.calls[0][3]:
            targets = dict.fromkeys(range(len(lines)), tgt)
        return lines, targets
    # Every call, in order, each over its own body.
    lines = []
    for row, body, call in zip(src.detail, bodies, src.calls, strict=True):
        lines.append(fog_line(row, t, cols))
        if tgt := call[3]:
            # The detail row itself too: it is this program's row
            # about this call, and its argument column is the
            # elided path
            targets[len(lines) - 1] = tgt
            for j in range(len(body)):
                targets[len(lines) + j] = tgt
        lines.extend(body)
    return lines, targets


# The rows a Write or an Update shows open under its row. The whole fold is a
# click or ^O away.
BRIEF_ROWS = 6

# What shows itself open, short.
_OPEN_BRIEF = {"Write", "Update"}


class Brief:
    """What an edit's short body is drawn from: its call body."""

    __slots__ = ("src",)

    def __init__(self, src: CallBody) -> None:
        self.src = src


def _written_view(view: dict) -> dict:
    """A Write's first lines as a diff view: each one `+`, numbered from where
    it landed, so it is drawn as an edit is (`ui/diffview.py`)."""
    start = int(view.get("start", 1) or 1)
    items = list(view.get("items") or [])[:BRIEF_ROWS]
    return {
        "kind": "diff",
        "path": str(view.get("path", "")),
        "lines": [("+", start + i, x) for i, x in enumerate(items)],
    }


def _diff_lines(t: Theme, view: dict, cols: int, note: str) -> list[str]:
    """`view`'s diff rows under the rail, and `note` muted under them."""
    from yvsai.ui import diffview, fog

    lead = _render_to_line(f"[{t.border}]{fog.GUTTER}[/]  ")
    room = max(1, cols - len(fog.GUTTER) - 2)
    out = [lead + r for r in diffview.rows(view, t, room)]
    if note:
        out.append(
            _render_to_line(
                f"[{t.border}]{fog.GUTTER}[/]  [{t.muted}]{esc(note)}[/]"
            )
        )
    return out


def _glance(rows: list, room: int) -> list:
    """The first `room` rows of a diff, a change too long for what is left
    split down the middle, its removals then its additions."""
    out: list = []
    i = 0
    while i < len(rows) and len(out) < room:
        if str(rows[i][0]) not in ("-", "+"):
            out.append(rows[i])
            i += 1
            continue
        j = i
        while j < len(rows) and str(rows[j][0]) == "-":
            j += 1
        k = j
        while k < len(rows) and str(rows[k][0]) == "+":
            k += 1
        left = room - len(out)
        minus, plus = rows[i:j], rows[j:k]
        if len(minus) + len(plus) <= left or not minus or not plus:
            out.extend((minus + plus)[:left])
        elif left == 1:
            out.append(minus[0])
        else:
            half = left // 2
            out.extend(minus[:half] + plus[: left - half])
        i = k
    return out


def _one(view: dict, ok: bool) -> CallBody:
    src = CallBody()
    src.calls.append((view, ok, "", None))
    return src


def brief_rows(src: CallBody, t: Theme, cols: int) -> list[str] | None:
    """A Write's or an Update's short body at `cols`, or None where it has
    none."""
    if len(src.calls) != 1:
        return None
    view, ok, _result, _target = src.calls[0]
    if not ok or not isinstance(view, dict):
        return None
    if view.get("written"):
        drawn = _written_view(view)
        left = int(view.get("items_total") or 0) - len(drawn["lines"])
        if not drawn["lines"]:
            return None
        note = (
            f"… {left} more line{'' if left == 1 else 's'}" if left > 0 else ""
        )
        return _diff_lines(t, drawn, cols, note)
    if view.get("kind") != "diff":
        return None
    lines = list(view.get("lines") or [])
    first = next(
        (i for i, r in enumerate(lines) if str(r[0]) in ("-", "+")), None
    )
    if first is None:
        return None
    window = _glance(lines[first:], BRIEF_ROWS)
    seen = sum(1 for r in window if str(r[0]) in ("-", "+"))
    total = int(view.get("adds", 0) or 0) + int(view.get("dels", 0) or 0)
    left = max(0, total - seen)
    note = (
        f"… {left} more changed line{'' if left == 1 else 's'}" if left else ""
    )
    return _diff_lines(t, dict(view, lines=window), cols, note)


def _body_cap(view: dict) -> int:
    """Rows a body may take."""
    cap = _BODY_LINES[view["kind"]]
    if view.get("kind") == "exit" and view.get("tests"):
        # A headline, failures and their count, passes and theirs.
        cap = 1 + _TEST_FAILS + 1 + _TEST_PASSES + 1
    given = int(view.get("lines_in", 1) or 1)
    if view.get("kind") == "exit" and given > 1:
        cap += given + 1
    return cap


def _plain_line(text) -> str:
    return _CONTROLS.sub("", _ESCAPES.sub("", str(text).expandtabs(4)))


def _fit_line(text: str, cells: int) -> str:
    """One line of a result in `cells` cells."""
    if visible_len(text) <= cells:
        return text
    from yvsai.tools.rows import words
    from yvsai.ui import fog

    if "/" in text and not any(ch.isspace() for ch in text.strip()):
        return fog._elide(text, cells)
    lead = text[: len(text) - len(text.lstrip())]
    return lead + words(text.strip(), cells - visible_len(lead))


def _body_rows(t: Theme, view, ok: bool, result: str, cols: int) -> list[str]:
    """What opens behind a call's row: the tool's own view, capped per kind, or
    the tail of an error when the call failed."""
    from yvsai.ui import fog

    avail = max(20, cols - len(fog.GUTTER) - 2)
    out: list[str] = []

    def line(text: str, style: str) -> str:
        text = _CONTROLS.sub("", _ESCAPES.sub("", str(text).expandtabs(4)))
        return _render_to_line(
            f"[{t.border}]{fog.GUTTER}[/]  [{style}]{esc(text[:avail])}[/]"
        )

    kind = (view or {}).get("kind")
    if view and ok and view.get("written"):
        return brief_rows(_one(view, ok), t, cols) or []
    if view and kind == "diff":
        # The file's own numbers, its syntax colours, the changed lines
        # tinted to the band's edge and the changed words more
        # (`ui/diffview.py`).
        from yvsai.ui import diffview

        lead = _render_to_line(f"[{t.border}]{fog.GUTTER}[/]  ")
        cap = _body_cap(view)
        drawn = diffview.rows(view, t, max(1, cols - len(fog.GUTTER) - 2))
        out = [lead + r for r in drawn[:cap]]
        if note := _cut_note(view, cap):
            out.append(line(note, t.muted))
        return out
    if view and kind in _BODY_LINES:
        cap = _body_cap(view)
        for marker, text in _body_for(view, avail)[:cap]:
            style = (
                t.diff_added
                if marker == "+"
                else t.diff_removed
                if marker == "-"
                else t.muted
            )
            out.append(line(text, style))
        if note := _cut_note(view, cap):
            out.append(line(note, t.muted))
        return out
    if not ok and result:
        # The error, which is the one thing anyone opens a failure for.
        rows = [ln for ln in str(result).splitlines() if ln.strip()]
        for text in rows[:_ERROR_ROWS]:
            out.append(line(_fit_line(_plain_line(text), avail), t.muted))
        more = getattr(result, "more", len(rows) - _ERROR_ROWS)
        if more > 0:
            out.append(line(f"… {more} more lines", t.muted))
    return out


class Rule:
    """A full-width rule, kept so the resize re-bake can redraw it."""

    __slots__ = ("kind", "label", "extra")

    def __init__(self, kind: str, label: str = "", extra: str = "") -> None:
        self.kind = kind  # "user_top" | "user_bottom" | "banner"
        self.label = label
        # The right-hand words, as drawn: the banner's project and
        # clock.
        self.extra = extra


def _rule_markup(r: Rule, t: Theme, cols: int) -> str:
    """One rule as rich markup, for printing or for baking."""
    from yvsai.ui import caps

    if r.kind == "user_top":
        return (
            f"[{t.border}]"
            f"{esc(caps.rule(caps.CAPS[3], r.label, '━', caps.CAPS[2], cols))}"
            f"[/]"
        )
    if r.kind == "banner":
        return _banner_rule_markup(r, t, cols)
    return f"  [{t.border}]{'─' * max(4, cols - 2)}[/]"


def _banner_rule_markup(r: Rule, t: Theme, cols: int) -> str:
    """`◤━ ✷ yvsai ━━━ <scope> · HH:MM ━◥`, the one-row banner."""
    from yvsai.ui import caps

    plain = caps.rule(caps.CAPS[0], r.label, "━", caps.CAPS[1], cols, r.extra)
    if r.extra and r.extra not in plain:
        plain = caps.rule(caps.CAPS[0], r.label, "━", caps.CAPS[1], cols)
    head = f"{caps.CAPS[0]}━ "
    if r.label and plain.startswith(head + r.label):
        rest = plain[len(head) + len(r.label) :]
        tail = ""
        if r.extra and rest.endswith(f" {r.extra} ━{caps.CAPS[1]}"):
            fill = rest[: -len(f" {r.extra} ━{caps.CAPS[1]}")]
            tail = (
                f"[{t.border}]{esc(fill)}[/] [{t.muted}]{esc(r.extra)}[/] "
                f"[{t.border}]━{caps.CAPS[1]}[/]"
            )
        else:
            tail = f"[{t.border}]{esc(rest)}[/]"
        return (
            f"[{t.border}]{esc(head)}[/][bold {t.accent}]{esc(r.label)}[/]"
            + tail
        )
    return f"[{t.border}]{esc(plain)}[/]"


def banner_rule(t: Theme, rule: Rule, remember: bool = True) -> None:
    """Print the one-row banner and, while it lands in the transcript, remember
    it, so a resize redraws it at the new width."""
    idx = _transcript.mark() if (remember and _transcript is not None) else -1
    console().print(
        _rule_markup(rule, t, width()), no_wrap=True, overflow="crop"
    )
    if idx >= 0:
        _transcript.remember(idx, rule)


# The printed heading, as it reaches the screen. `sources.parse` has already
# decided there IS a section.
_PRINTED_HEAD = re.compile(
    r"^\s{0,3}(?:#{1,6}\s+)?\**\s*sources\s*\**\s*:?\s*\**\s*$"
    r"|^\s{0,3}\**\s*sources\s*\**\s*:",
    re.I,
)
# How far back a section may start.
_HEAD_SCAN = 200


def _sources_head(tr) -> int | None:
    """Where the printed Sources section starts, or None."""
    lines = tr.lines
    lo = max(0, len(lines) - _HEAD_SCAN)
    for i in range(len(lines) - 1, lo - 1, -1):
        if _PRINTED_HEAD.match(_ANSI.sub("", lines[i]).strip()):
            return i
    return None


def fold_sources(text: str, t: Theme) -> bool:
    """Fold an answer's Sources section into one row on the rail."""
    from yvsai.ui import fog
    from yvsai.ui import sources as _sources

    if _transcript is None:
        return False
    srcs = _sources.parse(text, at_end=True)
    if not srcs:
        return False
    start = _sources_head(_transcript)
    if start is None:
        return False
    cols = width()
    row = fog.Row(
        mark="⌁",
        verb="Sources",
        arg=_sources.head(srcs),
        result="⋯",
        prose=True,
    )
    blk = _transcript.fold_from(
        start,
        "sources",
        fog_line(row, t, cols),
        lines=_sources.body(srcs, t, cols),
        targets=_sources.targets(srcs),
        source=list(srcs),
    )
    if blk is None:
        return False
    # Registered like every other rail row, so a resize redraws the head as
    # well as the grid under it.
    _transcript.remember(blk.anchor, row)
    return True


def rebake_body(source, t: Theme, cols: int, kind: str) -> list[str]:
    """Re-compose a block's body at `cols`, by what the body IS."""
    if kind == "sources":
        from yvsai.ui import sources as _sources

        return _sources.body(list(source or []), t, cols)
    if kind == "picture":
        from yvsai.ui import picture

        return picture.rebake(source, cols)
    if kind == "step":
        from yvsai.ui import steps

        return steps.rebake_body(source, t, cols)
    if isinstance(source, PasteBody):
        return paste_body(source, t, cols)
    if isinstance(source, KeptBody):
        return kept_body(source, t, cols)
    if isinstance(source, CallBody):
        lines, targets = _call_body(source, t, cols)
        if source.block is not None:
            source.block.targets = targets
        return lines
    return think_body(list(source or []), cols)


def rebake_row(row, t: Theme, cols: int) -> str | list[str]:
    """Redraw one remembered row at `cols`, whatever kind it is."""
    if isinstance(row, Flow):
        if getattr(_here, "cap", None) is None:
            with drawing_at(cols):
                return flow_rows(row)
        return flow_rows(row)
    if isinstance(row, Rule):
        return _render_to_line(_rule_markup(row, t, cols))
    if isinstance(row, Brief):
        return brief_rows(row.src, t, cols) or []
    from yvsai.ui import picture

    if isinstance(row, picture.Cap):
        return row.line(t, cols)
    if isinstance(row, Aside):
        return _render_to_line(_aside_markup(row, t, cols))
    from yvsai.ui import codeblock

    if isinstance(row, codeblock.KINDS):
        return codeblock.draw(row, t, cols)
    from yvsai.ui import setrow

    if isinstance(row, setrow.Set):
        return setrow.line(row, t, cols)
    from yvsai.ui import steps

    if isinstance(row, steps.StepRow):
        return row.line(t, cols)
    return fog_line(row, t, cols)


def fog_line(row, t: Theme, cols: int) -> str:
    """A fog row as pre-rendered ANSI, ready for the line buffer."""
    from yvsai.ui import fog

    return _render_to_line(fog.markup(row, t, cols))


def tool_start(display: str, header: str, t: Theme) -> None:
    """Announce a tool call before it runs."""
    from yvsai.ui import fog

    c = console()
    global _live, _batch, _answer_at
    _answer_at = None
    fog_open()
    group("trail")
    # A call that just started is not the one an approval is waiting on.
    hold_live("")
    verb = fog.verb_for(display)
    # The feed in steps: a read, a search or a listing is drawn into the
    # step it belongs to, whose live row says what is running
    from yvsai.ui import steps

    try:
        took = steps.begin_call(t, display, header)
    except Exception:  # noqa: BLE001
        took = False
    if took:
        steps.mark_taken()
        _batch = None
        _live = None
        return
    if (
        _batch is not None
        and _batch["verb"] == verb
        and _transcript is not None
    ):
        # Already inside a batch of this tool.
        idx = _transcript.mark()
        row = fog.Row(mark="◍", verb="", arg=header, result="…")
        c.print(fog.markup(row, t, width()), no_wrap=True, overflow="crop")
        _transcript.remember(idx, row)
        _batch["live_idx"] = idx
        _live = {
            "idx": idx,
            "row": row,
            "display": display,
            "header": header,
            "verb": verb,
            "theme": t,
            "phase": 0,
            "t0": time.monotonic(),
        }
        return
    _batch = None
    idx = _transcript.mark() if _transcript is not None else -1
    row = fog.Row(mark="◍", verb=verb, arg=header, result="…")
    # no_wrap, because replace_line repaints ONE line by index and rich
    # will happily turn a 90-column URL into three rows
    c.print(
        fog.markup(row, t, width()),
        no_wrap=True,
        overflow="crop",
    )
    if idx >= 0:
        _transcript.remember(idx, row)
        _live = {
            "idx": idx,
            "row": row,
            "display": display,
            "header": header,
            "verb": verb,
            "theme": t,
            "phase": 0,
            "t0": time.monotonic(),
        }


# A body worth keeping is worth bounding.
_KEPT_BODY_LINES = 200


def _keep_body(t: Theme, result: str, view: dict | None = None) -> None:
    """Put the raw result behind ^O, under a row that says what it is."""
    from yvsai.core import provenance
    from yvsai.ui import fog

    result = provenance.bare(result or "")
    lines = result.rstrip("\n").splitlines()
    if not lines or _transcript is None:
        return
    view = view or {}
    said = view.get("kept_arg")
    if said is None:
        text = result.lstrip()
        said = "" if text[:1] in ("{", "[") else fog.lead_words(text)
    n = len(lines)
    row = fog.Row(
        mark="◈",
        verb=str(view.get("kept_verb") or "Output"),
        arg=fog.Prose(str(said)),
        result=f"{n} line{'' if n == 1 else 's'} ⋯",
    )
    _kept_row(row, "", lines, t)


def _reports_of(view: dict | None, t: Theme) -> None:
    """The reports a call took for itself each as its own Report row under the
    call's."""
    for rep in (view or {}).get("reports") or []:
        try:
            report_row(
                str(rep.get("who", "")),
                str(rep.get("status", "")),
                str(rep.get("text", "")),
                t,
                meta={
                    k: rep.get(k)
                    for k in ("calls", "elapsed", "files")
                    if rep.get(k)
                },
            )
        except Exception:  # noqa: BLE001
            pass


def open_last_call() -> None:
    """Open the newest call's body, as a click on it would."""
    blk = _batch.get("block") if _batch is not None else None
    if blk is None or _transcript is None:
        return
    if blk.collapsed and any(str(ln).strip() for ln in blk.lines or ()):
        _transcript.toggle(blk)


def tool_block(*args, **kwargs) -> None:
    """Land a tool call's row, then draw what waited for it to land."""
    from yvsai.ui import steps

    taken = steps.taking()
    if (
        not taken
        and not kwargs.get("header_printed")
        and steps.pending_call()
        and len(args) >= 4
    ):
        # A call drawn with no live row before it is offered to the
        # step here.
        try:
            if steps.begin_call(args[3], args[0], args[1]):
                steps.mark_taken()
                taken = True
        except Exception:  # noqa: BLE001
            taken = False
    start = -1
    if taken and _transcript is not None:
        kwargs["header_printed"] = False
        end_batch()
        start = _transcript.mark()
        steps.start_unit()
    try:
        _tool_block_rows(*args, **kwargs)
    finally:
        flush_after_call()
        if start >= 0:
            end_batch()
            ok = kwargs.get("ok", args[4] if len(args) > 4 else True)
            try:
                steps.land(start, bool(ok), bool(kwargs.get("denied")))
            except Exception:  # noqa: BLE001
                pass
        else:
            steps.done_call()


def _tool_block_rows(
    display: str,
    header: str,
    result: str,
    t: Theme,
    ok: bool = True,
    elapsed: str = "",
    max_lines: int = 4,
    header_printed: bool = False,
    view: dict | None = None,
    denied: bool = False,
    report: bool = False,
) -> None:
    """A tool call and its result."""
    c = console()
    global _live
    head_idx = _live.get("idx", -1) if _live is not None else -1
    # The tool has finished. A failure blinks briefly to catch the eye,
    # then settles.
    if _live is not None and _transcript is not None:
        # The head stops animating either way. Its RESULT is written
        # below, by the batch that owns it.
        _live = None
    if not header_printed:
        # A fog ROW, the same as tool_start draws
        from yvsai.ui import fog

        group("trail")
        idx = _transcript.mark() if _transcript is not None else -1
        row = fog.Row(
            mark="⧫" if ok else "✗",
            verb=fog.verb_for(display),
            arg=header,
            result=elapsed if elapsed not in ("", "0.0s", "—") else "",
        )
        c.print(fog.markup(row, t, width()), no_wrap=True, overflow="crop")
        if idx >= 0:
            _transcript.remember(idx, row)
            head_idx = idx

    global _batch
    if _transcript is not None:
        if display in _NEVER_BATCH:
            # A write is worth its own row: a batch is for calls
            # you notice in aggregate, and "three files written" is
            # not one.
            _batch = None
        _fog_add(
            t,
            display,
            header,
            head_idx,
            ok,
            view,
            denied=denied,
            result=result,
            report=report,
        )
        if display in _NEVER_BATCH:
            blk = _batch.get("block") if _batch is not None else None
            if blk is not None:
                # Folded like everything else
                _transcript.collapse_all("call")
                short = None
                if display in _OPEN_BRIEF and ok:
                    short = brief_rows(_batch["src"], t, width())
                if short:
                    _transcript.open_brief(blk, Brief(_batch["src"]), short)
            _batch = None
    else:
        # No transcript: a child, which runs with screen=None, or
        # anything that swapped the buffer between calls.
        _batch = None

    if view and view.get("kind") in _BODY_LINES and _transcript is not None:
        # The rail row carried the result and its body is behind the
        # row. Only a keep_body tool has more to say.
        if view.get("keep_body"):
            _keep_body(t, result, view)
        _reports_of(view, t)
        if view.get("kind") == "file":
            # A picture is a block of its own under the row, so it
            # can be drawn again when the window moves
            # (`ui/picture.py`).
            from yvsai.ui import picture

            try:
                picture.show(display, header, view, t)
            except Exception:  # noqa: BLE001
                pass
        return

    if view and view.get("kind") in _BODY_LINES:
        # The tool described its own result, so draw that and stop.
        # Printing both would be one result stated twice, in two
        # formats.
        start = _transcript.mark() if _transcript is not None else -1
        # From the *second* call, not the first.
        in_batch = (
            _batch is not None
            and _batch.get("verb") == _verb_of(display)
            and _batch["b"].n > 1
        )
        tool_summary(
            t,
            view=view,
            ok=ok,
            elapsed=elapsed,
            subject=header if in_batch else "",
        )
        if _transcript is not None and start >= 0:
            # Fold it, then close the ones above.
            summary = _fold_summary(t, view, ok, elapsed)
            if _transcript.fold_from(start, "result", summary) is not None:
                _transcript.collapse_all("result")
        if view.get("keep_body"):
            _keep_body(t, result, view)
        _reports_of(view, t)
        return

    if _transcript is not None and display not in _NEVER_BATCH:
        if view and view.get("keep_body"):
            _keep_body(t, result, view)
        return

    lines = (result or "").rstrip("\n").splitlines()
    if not lines:
        return

    tick = f"[{t.ok}]✓[/]" if ok else f"[{t.error}]✗[/]"
    sumcol = t.muted if ok else t.error
    # Truncate ourselves and forbid rich from wrapping: a wrapped path
    # continues at column 0, outside the gutter, and the block stops
    # reading as one thing.
    avail = max(24, width() - 8)
    home = str(Path.home())

    def _clean(x: str) -> str:
        from yvsai.ui import fog

        return fog._flat(str(x).expandtabs(4)).replace(home, "~")

    def _fit(x: str) -> str:
        return _fit_line(x, avail)

    first = _clean(lines[0])
    if not ok and first[:6].lower() == "error:":
        # The ✗ already says it.
        first = first[6:].lstrip()
    # The time only beside a line that fits whole with it: cropped at the
    # band's edge it left a bare `·` after the last word.
    el = ""
    if elapsed and elapsed != "—":
        if visible_len(first) + 3 + visible_len(elapsed) <= avail:
            el = f" [{t.muted}]· {elapsed}[/]"
    c.print(
        f"  [{t.muted}]{t.result_glyph}[/] {tick} [{sumcol}]{esc(_fit(first))}[/]{el}",
        no_wrap=True,
        overflow="ignore",
        crop=True,
    )

    # Blank lines inside a tool result are padding from the tool, not
    # content.
    body = [l for l in lines[1:] if l.strip()]
    shown = body[:max_lines]
    for ln in shown:
        marker = ln[6:7] if len(ln) > 6 and ln[:5].strip().isdigit() else ""
        text = _fit(_clean(ln))
        if marker == "+":
            style = t.diff_added
        elif marker == "-":
            style = t.diff_removed
        elif ln.strip().startswith("hint:"):
            style = t.warn
        else:
            style = t.muted
        c.print(
            f"  [{t.border}]│[/] [{style}]{esc(text)}[/]",
            no_wrap=True,
            overflow="ignore",
            crop=True,
        )
    if len(body) > max_lines:
        # Never truncate silently: state the exact count and the key
        # that undoes it, or the user cannot tell a short result from a
        # cut one.
        n = len(body) - max_lines
        # The count stays: that is the information, and a folded result
        # that looks complete is a silent truncation.
        text = (
            f"… {n} hidden ⋯"
            if width() < 80
            else f"… {n} more line{'' if n == 1 else 's'} hidden ⋯"
        )
        if _transcript is not None:
            # The fold summary is written into the line buffer
            # verbatim, so it must be pre-rendered ANSI
            summary = f"  \033[2m│ {text}\033[0m"
            start = _transcript.mark()
            for ln in body[max_lines:]:
                c.print(
                    f"  [{t.border}]│[/] [{t.muted}]{esc(_fit(ln))}[/]",
                    no_wrap=True,
                    overflow="ignore",
                    crop=True,
                )
            if _transcript.fold_from(start, "output", summary) is not None:
                return
        c.print(
            f"  [{t.border}]│[/] [{t.muted}]{text}[/]",
            no_wrap=True,
            overflow="ignore",
            crop=True,
        )


# How many lines of a result body are worth showing before folding.
_BODY_LINES = {
    "diff": 14,
    "matches": 6,
    "exit": 6,
    "count": 6,
    "text": 8,
    # A path wrapped over as many rows as it needs, plus the click row.
    "file": 6,
}


def human_bytes(n: int) -> str:
    n = int(n or 0)
    if n < 1024:
        return f"{n} B"
    for unit, div in (("KB", 1024), ("MB", 1024**2), ("GB", 1024**3)):
        v = n / div
        if v < 1024 or unit == "GB":
            return f"{v:.1f} {unit}" if v < 10 else f"{v:.0f} {unit}"
    return f"{n} B"


def _summary_for(view: dict, cols: int) -> str:
    """`_summary_of`, and after an edit a language server read, how many issues
    it found: `+3 −1 · 2 issues`, the server's lines behind the fold
    (`_body_for`)."""
    head = _summary_of(view, cols)
    n = view.get("lsp_issues")
    if isinstance(n, int) and n > 0:
        head = f"{head} · {n} issue{'' if n == 1 else 's'}"
    return head


def _summary_of(view: dict, cols: int) -> str:
    """The one line that answers whatever question this tool raises."""
    k = view.get("kind")
    tight = cols < 96
    if k == "diff":
        return f"+{view.get('adds', 0)} −{view.get('dels', 0)}"
    if k == "matches" and view.get("summary"):
        return str((view.get("short") if tight else None) or view["summary"])
    if k == "matches":
        n, files = view.get("total", 0), view.get("files") or []
        nf = len({f[0] for f in files}) or len(files)
        return (
            f"{n} in {nf} files"
            if tight
            else (
                f"{n} match{'' if n == 1 else 'es'} in {nf} file"
                f"{'' if nf == 1 else 's'}"
            )
        )
    if k == "exit" and view.get("tests"):
        # `41 passed · 0 failed · 6.2s`, the widest form the column
        # holds
        from yvsai.core import testrun
        from yvsai.ui import fog

        room = fog.fields(cols)[1]
        code = int(view.get("code", 0) or 0)
        for form in testrun.summaries(view["tests"], code):
            if visible_len(form) <= room:
                return form
        return f"exit {code}"
    if k == "exit":
        code, n = view.get("code", 0), view.get("lines", 0)
        given = int(view.get("lines_in", 1) or 1)
        if given > 1:
            # The count of lines the row could not show, ahead of
            # the exit code, and only where the result field holds
            # it
            from yvsai.ui import fog

            full = f"{given} lines · exit {code}"
            if len(full) <= fog.fields(cols)[1]:
                return full
            return f"exit {code}"
        return (
            f"exit {code}"
            if tight or not n
            else f"exit {code} · {n} line{'' if n == 1 else 's'}"
        )
    if k in ("count", "text"):
        if view.get("forms"):
            # Widest first, and the first the result column holds
            # whole. The last form is drawn regardless.
            from yvsai.ui import fog

            room = fog.fields(cols)[1]
            forms = [str(f) for f in view["forms"]]
            return next(
                (f for f in forms if visible_len(f) <= room), forms[-1]
            )
        return str(
            (view.get("short") if tight else view.get("summary"))
            or view.get("summary")
            or ""
        )
    if k == "file":
        # `PNG 1200×800 · 47 KB`.
        label = str(view.get("label") or "file")
        dims = view.get("dims")
        size = human_bytes(view.get("size") or 0)
        if dims:
            head = f"{label} {dims[0]}×{dims[1]}"
            return head if tight else f"{head} · {size}"
        return f"{label} · {size}"
    return ""


def _body_for(view: dict, avail: int = 0) -> list[tuple[str, str]]:
    """`_body_of`, with a language server's lines after an edit last."""
    rows = _body_of(view, avail)
    lines = view.get("lsp_lines")
    if isinstance(lines, list) and lines:
        rows = [*rows, ("", ""), *((" ", str(ln)) for ln in lines)]
    return rows


def _body_of(view: dict, avail: int = 0) -> list[tuple[str, str]]:
    """(marker, text) pairs."""
    k = view.get("kind")
    if k == "file":
        path = str(view.get("path") or "")
        rows = [path]
        if avail > 0 and len(path) > avail:
            rows = [path[i : i + avail] for i in range(0, len(path), avail)]
        return [(" ", r) for r in rows] + [(" ", "click to open")]
    if k == "diff":
        # Rows arrive as (marker, line number, text) and the marker is
        # a *style key* from here on, not content
        out = []
        for row in view.get("lines") or []:
            if len(row) == 2:
                m, txt = row
                out.append((m, f"{m}{txt}"))
                continue
            m, n, txt = row
            if not m.strip() and not str(txt).strip() and not n:
                out.append(("", ""))  # the gap between two hunks
                continue
            out.append((m, f"{n:>5} {m or ' '} {txt}"))
        return out
    if k == "matches":
        out = []
        for f in view.get("files") or []:
            path, line, text = (list(f) + ["", "", ""])[:3]
            where = f"{path}:{line}" if line else str(path)
            out.append((" ", f"{where}  {text}" if text else where))
        return out
    if k == "exit":
        # The tail. When a command fails the error is at the end, and
        # the head is the least useful part of a failure.
        tail = [(" ", str(x)) for x in (view.get("tail") or [])]
        if view.get("tests"):
            tail = _test_rows(view["tests"])
        if int(view.get("lines_in", 1) or 1) > 1:
            # The whole command first, over a thin rule: the row
            # showed its first line and a count, and this is where
            # the rest is.
            given = [
                (" ", ln)
                for ln in str(view.get("command") or "").splitlines()
                if ln.strip()
            ]
            return given + [("─", "─" * max(4, min(avail or 24, 24)))] + tail
        return tail
    if k in ("count", "text"):
        items = view.get("items") or view.get("body") or []
        return [(" ", str(x)) for x in items]
    return []


# A test run's fold: its headline, the failures, a few passes by name.
_TEST_FAILS = 8
_TEST_PASSES = 3


def _test_rows(run: dict) -> list[tuple[str, str]]:
    from yvsai.core import testrun

    rows = [(" ", testrun.headline(run))]
    fails = run.get("failures") or []
    for name, why in fails[:_TEST_FAILS]:
        rows.append(("-", f"✗ {name}" + (f"  {why}" if why else "")))
    more = int(run.get("failed", 0)) - min(len(fails), _TEST_FAILS)
    if more > 0:
        rows.append(("-", f"… {more} more failed"))
    passes = run.get("passes") or []
    for name, secs in passes[:_TEST_PASSES]:
        rows.append(("+", f"✓ {name}" + (f" {secs}" if secs else "")))
    if passes:
        more = int(run.get("passed", 0)) - min(len(passes), _TEST_PASSES)
        if more > 0:
            rows.append((" ", f"… {more} more passed"))
    return rows


def _cut_note(view: dict, shown: int) -> str:
    """What the body left out, or "" when it left out nothing."""
    k = view.get("kind")
    if k == "file":
        # The rows here are one path wrapped and one affordance. There
        # is nothing behind a file's body to leave out.
        return ""
    if k == "exit" and view.get("tests"):
        return ""  # its rows count what they leave out themselves
    if k == "exit":
        gone = int(view.get("lines", 0)) - len(view.get("tail") or [])
        if gone <= 0:
            return ""
        return f"… {gone} earlier line{'' if gone == 1 else 's'}"
    if k == "matches":
        files = view.get("files") or []
        if unseen := int(view.get("unseen", 0) or 0):
            gone = max(0, len(files) - shown) + unseen
            return f"… {gone:,} more match{'' if gone == 1 else 'es'}"
        gone = len(files) - shown
        if gone <= 0:
            return ""
        nf = len({f[0] for f in files[shown:]})
        return (
            f"… {gone} more match{'' if gone == 1 else 'es'} in {nf} file"
            + ("" if nf == 1 else "s")
        )
    if k == "diff":
        # Whole hunks, counted by the tool.
        cut = int(view.get("hunks_cut", 0))
        if cut:
            return f"… {cut} more hunk{'' if cut == 1 else 's'}"
        # A hunk trimmed to fit is still a cut.
        rows = int(view.get("rows_cut", 0))
        if rows:
            return f"… {rows} more line{'' if rows == 1 else 's'}"
    total = view.get("items_total")
    rows = len(_body_for(view))
    gone = (rows if total is None else int(total)) - min(shown, rows)
    return f"… {gone} more" if gone > 0 else ""


def _fold_summary(t: Theme, view: dict, ok: bool, elapsed: str) -> str:
    """The one line a folded result shows."""
    # No elapsed and no sentence: the head line directly above already
    # carries the tool, its argument and the duration.
    mark = "✓" if ok else "✗"
    return f"  \033[2m{mark} {_summary_for(view, width())} ⋯\033[0m"


def tool_summary(
    t: Theme,
    *,
    view: dict | None,
    ok: bool,
    elapsed: str = "",
    subject: str = "",
) -> None:
    """Draw a result the tool described."""
    if not view or view.get("kind") not in _BODY_LINES:
        return
    c = console()
    cols = width()
    head = _summary_for(view, cols)
    if not head:
        return
    tick = f"[{t.ok}]✓[/]" if ok else f"[{t.error}]✗[/]"
    el = f" [{t.muted}]· {elapsed}[/]" if elapsed and elapsed != "—" else ""
    # Only what the caller passed.
    lead = f"  [{t.muted}]{t.result_glyph}[/] {tick} "
    if subject:
        head = f"{esc(subject)}  {head}"
    c.print(
        f"{lead}[{t.accent}]{esc(head)}[/]{el}",
        no_wrap=True,
        overflow="crop",
    )

    avail = max(20, cols - 8)
    cap = _body_cap(view)
    for marker, text in _body_for(view)[:cap]:
        style = (
            t.diff_added
            if marker == "+"
            else t.diff_removed
            if marker == "-"
            else t.muted
        )
        # `text` is the whole line: _body_for composes it, because a
        # diff row leads with its file line number and the marker
        # belongs after it.
        line = text
        c.print(
            f"  [{t.border}]│[/] [{style}]{esc(line[:avail])}[/]",
            no_wrap=True,
            overflow="crop",
        )
    if note := _cut_note(view, cap):
        c.print(
            f"  [{t.border}]│[/] [{t.muted}]{esc(note[:avail])}[/]",
            no_wrap=True,
            overflow="crop",
        )


def hang(text: str, indent: int) -> str:
    """Wrap so a continuation lines up under the first line, not at column 0."""
    room = max(20, width() - indent)
    rows: list[str] = []
    for para in str(text).split("\n"):
        if not para.strip():
            rows.append("")
            continue
        rows += [ln.plain for ln in RText(para).wrap(console(), room)] or [
            para
        ]
    # Every row after the first, including the ones you typed yourself
    return ("\n" + " " * indent).join(rows)


def _note(text: str, t: Theme, mark: str, style: str) -> None:
    """One shape for every note: two spaces, a mark, and a hanging indent."""
    lead = f"  {mark} " if mark else "  "
    # Wrapped at the window it is drawn in, and again at the next.
    flowing(
        lambda: console().print(
            f"[{style}]{lead}{esc(hang(text, len(lead)))}[/]",
            no_wrap=True,
            overflow="ignore",
            crop=True,
        )
    )


def notice_row(
    verb: str, text: str, t: Theme, tail: str = "", mark: str = "✦"
) -> None:
    """A notice on the rail: a lesson promoted, a page written, a sudo request
    queued."""
    from yvsai.ui import fog

    _steps_close()
    end_batch()
    group("trail")
    row = fog.Row(mark=mark, verb=verb, arg=text, result=tail, prose=True)
    idx = _transcript.mark() if _transcript is not None else -1
    console().print(fog.markup(row, t, width()), no_wrap=True, overflow="crop")
    if idx >= 0:
        _transcript.remember(idx, row)


# A report's status the runtime recorded as not done: the row's mark is ✗ as
# well as the word, so a failure is a shape and not a colour alone.
_REPORT_FAILED = frozenset({"failed", "died", "killed", "error"})

# The notes `child._report` opens a report with, in the agent's voice.
_REPORT_SAYS_STATUS = "[not fully done — "
_REPORT_NOTES = ("[blocked — ", "[no answer — ")


def _report_lead(text: str) -> str:
    """The opening words of a report for its row, past the child's own note
    where that note only restates the status."""
    from yvsai.ui import fog

    paras = str(text or "").strip().split("\n\n")
    first = paras[0].strip()
    if first.startswith(_REPORT_SAYS_STATUS) and first.endswith("]"):
        paras = paras[1:]
    elif first.startswith(_REPORT_NOTES) and first.endswith("]"):
        paras[0] = first[1:-1]
    return fog.lead_words("\n\n".join(paras))


class KeptBody:
    """What a kept fold is drawn from, so a resize draws it again: a first row
    the runtime observed (a report's `7 calls · 3m12s · 2 files`, or nothing)
    and the kept text's own lines, unwrapped."""

    __slots__ = ("observed", "lines", "told")

    def __init__(
        self, observed: str, lines: list[str], *, told: bool = False
    ) -> None:
        self.observed = observed
        self.lines = lines
        self.told = told


def kept_body(src: KeptBody, t: Theme, cols: int) -> list[str]:
    """Kept text as rows on the rail: wrapped on words at `cols`, every line
    flattened first."""
    import textwrap

    from yvsai.ui import fog

    room = max(8, cols - visible_len(fog.GUTTER) - 2)
    rows: list[str] = []
    if src.observed:
        rows.append(src.observed)
    for line in src.lines:
        flat = fog._flat(line).rstrip()
        if not flat.strip():
            rows.append("")
            continue
        rows.extend(
            textwrap.wrap(flat, width=room, break_long_words=True)
            or [flat[:room]]
        )
    more = len(rows) - _KEPT_BODY_LINES
    if more > 0:
        rows = rows[:_KEPT_BODY_LINES] + [f"… {more} more lines"]
    return [
        _render_to_line(f"[{t.border}]{fog.GUTTER}[/][{t.muted}]{esc(r)}[/]")
        for r in rows
    ]


def report_row(
    who: str, status: str, text: str, t: Theme, meta: dict | None = None
) -> None:
    """A subagent's report, as its own row on the rail."""
    from yvsai.ui import fog

    meta = dict(meta or {})
    status = str(status or "").strip() or "message"
    lines = str(text or "").rstrip("\n").splitlines()
    n = len(lines)
    observed = fog.SEP.join(
        x
        for x in (
            f"{meta['calls']} calls" if str(meta.get("calls", "")) else "",
            str(meta.get("elapsed") or ""),
            f"{meta['files']} files" if str(meta.get("files", "")) else "",
            f"{meta['pages']} pages saved" if meta.get("pages") else "",
        )
        if x
    )
    row = fog.Row(
        mark="✗" if status in _REPORT_FAILED else "◈",
        verb="Report",
        # A sentence, so the band cuts it at its tail on a word.
        arg=fog.Prose(
            fog.SEP.join(
                x
                for x in (str(who or "agent"), status, _report_lead(text))
                if x
            )
        ),
        result=f"{n} line{'' if n == 1 else 's'} ⋯" if n else "",
    )
    _kept_row(row, observed, lines, t)


def folded_row(
    verb: str,
    text: str,
    lines: list[str],
    t: Theme,
    tail: str = "",
    mark: str = "◈",
) -> None:
    """A rail row with `lines` behind it, one click or ^O away: a sign-in's
    scopes, `┆ ◈ Scopes gmail.compose, gmail.drafts… 18 scopes ⋯`."""
    from yvsai.ui import fog

    row = fog.Row(mark=mark, verb=verb, arg=fog.Prose(text), result=tail)
    _kept_row(row, "", list(lines), t)


def result_row(
    verb: str,
    text: str,
    t: Theme,
    *,
    tail: str = "",
    mark: str = "✦",
    lines=(),
    path: bool = False,
    tell: bool = False,
) -> None:
    """What a command did, on one rail row, with its detail one click or ^O
    away: `┆ ◈ Plugin caveman off everywhere · 22 skills… next message ⋯`."""
    from yvsai.tools import rows as _rows
    from yvsai.ui import fog

    _steps_close()
    lines = [str(x) for x in lines]
    # The fold marker every fold in the band carries, in the result column:
    # a row with something behind it says so.
    folds = bool(lines) and into_screen()
    result = f"{tail} ⋯".strip() if folds else tail
    arg = _rows.home(text) if path else fog.Prose(text)
    row = fog.Row(mark=mark, verb=verb, arg=arg, result=result)
    if folds:
        _kept_row(row, "", lines, t, told=tell)
        return
    end_batch()
    group("trail")
    idx = _transcript.mark() if _transcript is not None else -1
    console().print(fog.markup(row, t, width()), no_wrap=True, overflow="crop")
    if idx >= 0:
        _transcript.remember(idx, row)
    for ln in lines:
        console().print(
            "    " + esc(fog._flat(ln)), no_wrap=True, overflow="crop"
        )


def _kept_row(
    row, observed: str, lines: list[str], t: Theme, *, told: bool = False
) -> None:
    """Draw `row` with `lines` folded behind it and remember both, so a resize
    redraws the row and the open body."""
    from yvsai.ui import fog

    end_batch()
    fog_open()
    group("trail")
    c = console()
    cols = width()
    if not into_screen():
        # A child, anything with no buffer, or a capture: the row is
        # the record and there is nothing here to fold it into.
        c.print(fog.markup(row, t, cols), no_wrap=True, overflow="crop")
        return
    src = KeptBody(observed, lines, told=told)
    blk = _transcript.add_block(
        "output", kept_body(src, t, cols), fog_line(row, t, cols), source=src
    )
    _transcript.remember(blk.anchor, row)


def error(text: str, t: Theme) -> None:
    _steps_close()
    end_batch()
    group("note")
    _note(text, t, "✗", t.error)


def ok(text: str, t: Theme) -> None:
    group("note")
    _note(text, t, "✓", t.ok)


def info(text: str, t: Theme) -> None:
    group("note")
    _note(text, t, "", t.muted)


def warn(text: str, t: Theme) -> None:
    _steps_close()
    end_batch()
    group("note")
    _note(text, t, "⚠", t.warn)


_after_call: list = []


def flush_after_call() -> None:
    """Draw every row that waited for a call to land."""
    while _after_call:
        item = _after_call.pop(0)
        if callable(item):
            item()
            continue
        text, t, tone = item
        _loop_check_row(text, t, tone)


def loop_check(text: str, t: Theme, tone: str = "note") -> None:
    """The loop's checker as its own voice."""
    if _live is not None:
        # Inside a call: printed now, the call's own row would fold
        # over it when it lands.
        _after_call.append((text, t, tone))
        return
    _loop_check_row(text, t, tone)


def _loop_check_row(text: str, t: Theme, tone: str) -> None:
    group("note")
    style = {"ok": t.ok, "gap": t.warn, "stop": t.error}.get(tone, t.accent)
    # A shape per tone, not a colour per tone.
    mark = {"ok": "⟢", "gap": "⟠", "stop": "⊘"}.get(tone, "⟐")
    _note(text, t, mark, style)


# The veil, before it has settled. `compacting_begin` records what the
# operation already knows, the call-level hooks below record what arrives.
_COMPACTING: dict | None = None

# The share of the rule an estimate may claim of the half it stands in.
_ESTIMATE_CAP = 0.9
# What the summary half may reach on tokens alone.
_TOKENS_CAP = 0.98
_WHOLE_CAP = 0.98


def compacting_begin(*, turns: int, before: int, budget: int) -> None:
    """A compaction has started."""
    global _COMPACTING
    _COMPACTING = {
        "turns": turns,
        "before": before,
        "budget": budget,
        # Which model call this is, of how many. Zero until the
        # summariser has cut its slices and says.
        "call": 0,
        "calls": 0,
    }


def compacting_call_begin(
    index: int,
    total: int,
    *,
    now: float | None = None,
    expect_ttft: float | None = None,
) -> None:
    """One model call of the compaction starts: `index` of `total`."""
    c = _COMPACTING
    if c is None:
        return
    c["call"] = max(1, int(index))
    c["calls"] = max(c["call"], int(total))
    c["t0"] = time.monotonic() if now is None else now
    c["expect"] = expect_ttft if expect_ttft and expect_ttft > 0 else None
    c["prompt_done"] = 0
    c["prompt_total"] = 0
    c["tokens"] = 0
    c["first"] = False


def compacting_prompt(processed: int, total: int) -> None:
    """The server said how much of the prompt it has read (llama.cpp's
    `prompt_progress`)."""
    c = _COMPACTING
    if c is None or not c.get("call"):
        return
    c["prompt_done"] = max(0, int(processed))
    c["prompt_total"] = max(0, int(total))


def compacting_token(n: int = 1) -> None:
    c = _COMPACTING
    if c is None or not c.get("call"):
        return
    c["tokens"] = c.get("tokens", 0) + max(0, int(n))
    c["first"] = True


def compacting() -> dict | None:
    return _COMPACTING


def compacting_progress(now: float | None = None) -> tuple[float, float]:
    c = _COMPACTING
    if c is None or not c.get("call"):
        return 0.0, 0.0
    if now is None:
        now = time.monotonic()
    read_solid = 0.0
    read_est = 0.0
    if c.get("first"):
        read_solid = 0.5
    elif c.get("prompt_total", 0) > 0:
        read_solid = 0.5 * min(1.0, c["prompt_done"] / c["prompt_total"])
    elif c.get("expect"):
        elapsed = max(0.0, now - c.get("t0", now))
        read_est = 0.5 * min(_ESTIMATE_CAP, elapsed / c["expect"])
    budget = max(1, int(c.get("budget") or 1))
    write = 0.5 * min(_TOKENS_CAP, c.get("tokens", 0) / budget)
    calls = max(1, int(c.get("calls") or 1))
    done = max(0, int(c.get("call") or 1) - 1)
    solid = (done + read_solid + write) / calls
    hatched = read_est / calls
    solid = min(_WHOLE_CAP, solid)
    hatched = min(hatched, _WHOLE_CAP - solid)
    return solid, hatched


def compacting_end() -> None:
    global _COMPACTING
    _COMPACTING = None


def fog_rule(
    cols: int, solid: float, hatched: float = 0.0, frame: int = 0
) -> str:
    """The veil rolling in: a gradient advancing across a rule."""
    if cols <= 0:
        return ""
    n_solid = max(0, round(cols * max(0.0, solid)))
    n_hatched = max(0, round(cols * max(0.0, hatched)))
    if n_solid + n_hatched <= 0:
        return ("░▒▓"[frame % 3] + "─" * cols)[:cols]
    # At least one cell of rule stays: the row is never full.
    over = n_solid + n_hatched - (cols - 1)
    if over > 0:
        n_hatched = max(0, n_hatched - over)
        over = n_solid + n_hatched - (cols - 1)
        if over > 0:
            n_solid = max(0, n_solid - over)
    if n_hatched:
        head = "▓" * n_solid + "▒" * max(0, n_hatched - 1) + "░"
    else:
        head = "▓" * max(0, n_solid - 2) + "▒░"
    return (head + "─" * cols)[:cols]


def veil(t: Theme, *, turns: int, before: int, after: int) -> None:
    """The veil: a rule marking where the conversation left context."""
    end_batch()
    c = console()
    saved = max(0, before - after)
    word = "turn" if turns == 1 else "turns"
    label = f" the veil · {turns} {word} · {_tok(saved)} out of context "
    cols = width()
    fade = "░▒▓"
    room = cols - len(label) - 2 * len(fade)
    if room < 4:
        # No space for the gradient. Keep the words: a rule that fits
        # by dropping its label is a row of dashes.
        label = f" the veil · {turns} {word} "
        room = max(2, cols - len(label))
        left = room // 2
        c.print(
            f"[{t.border}]{'─' * left}[/]"
            f"[{t.muted}]{esc(label)}[/]"
            f"[{t.border}]{'─' * (room - left)}[/]",
            no_wrap=True,
            overflow="crop",
        )
        return
    left = room // 2
    c.print(
        f"[{t.border}]{'─' * left}{fade}[/]"
        f"[{t.muted}]{esc(label)}[/]"
        f"[{t.border}]{fade[::-1]}{'─' * (room - left)}[/]",
        no_wrap=True,
        overflow="crop",
    )


def _tok(n: int) -> str:
    """Tokens as a user reads them."""
    if n >= 1_000_000:
        return f"{n / 1_000_000:.1f}M".replace(".0M", "M")
    if n >= 1000:
        return f"{n // 1000}k"
    return str(n)


# ----------------------------------------------------------------- banner

# The Fool: a spiral-pupilled eye inside a faceted eight-point star, with the
# loose dashes the source sigils carry outside their points.
_SIGIL = (
    "                   ⣠⡀",
    "                   ⣿⡇",
    "                   ⠙⠁",
    "                   ⣼⡄",
    "         ⢀⣄       ⣼⣿⣿⡄      ⢀⣀⡀",
    "         ⠙⢿⣷     ⣰⣿⣿⣿⣷⡀    ⢰⣿⠟⠁",
    "            ⢲⣶⣶⣶⣶⣿⣿⣿⣿⣿⣷⣶⣶⣶⣶⠂⠁",
    "            ⢸⣿⣿⠿⠟⠛⠛⠛⠛⠛⠛⠿⠿⣿⣿",
    "          ⢀⡀⠘⠉   ⢀⣴⣶⢶⣶⣄   ⠉ ⣀",
    " ⣠⣤⣤⣄ ⣀⣤⣶⣾⡟⠁     ⣾⡏⣠⣤⠈⢻⣧    ⠘⣿⣶⣦⣄⡀ ⣤⣤⣤⡀",
    " ⠈⠉⠉⠁ ⠈⠉⠛⠿⢷⡀     ⠙⢷⣾⠿⠁⠸⠟    ⣠⠿⠟⠋⠉  ⠉⠉⠉",
    "           ⠈⢠⣄⡀          ⣀⣤⠈",
    "            ⢸⣿⣿⣿⣶⣶⣦⣤⣤⣶⣶⣾⣿⣿⣿",
    "          ⢀⣀⠺⠛⠛⠛⠛⣿⣿⣿⣿⣿⡟⠛⠛⠛⠻⢂⣀",
    "         ⢰⣿⠟⠁    ⠘⣿⣿⣿⡟     ⠘⢿⣷⡄",
    "         ⠈⠁       ⠹⣿⡿⠁       ⠉",
    "                   ⠻⠃",
    "                   ⣤⡄",
    "                   ⣿⡇",
    "                   ⠈",
)

# Hand-drawn: there is no figlet here, and rendering a font down to cells
# turned the letterforms to mush at every size tried.
_WORDMARK = (
    "██╗    ██╗ ██╗    ██╗ ███████╗         █████╗  ██╗",
    "╚██╗  ██╔╝ ██║    ██║ ██╔════╝        ██╔══██╗ ██║",
    " ╚██╗██╔╝  ██║    ██║ ██║             ██║  ██║ ██║",
    "  ╚████╔╝  ██║    ██║ ███████╗ █████╗ ███████║ ██║",
    "   ╚██╔╝   ╚██╗  ██╔╝ ╚════██║ ╚════╝ ██╔══██║ ██║",
    "    ██║     ╚██╗██╔╝       ██║        ██║  ██║ ██║",
    "    ██║      ╚███╔╝   ███████║        ██║  ██║ ██║",
    "    ╚═╝       ╚══╝    ╚══════╝        ╚═╝  ╚═╝ ╚═╝",
)

_WORD_W = max(len(s) for s in _WORDMARK)
# Two gutters, not one.
_SIGIL_W = max(len(s) for s in _SIGIL)
_WORD_GUTTER = max(len(s) for s in _SIGIL[: len(_WORDMARK)]) + 2
_ROWS_GUTTER = _SIGIL_W + 2
_ART_W = max(_WORD_GUTTER + _WORD_W, _ROWS_GUTTER)


_MARKUP_TAG = re.compile(r"\[/?[a-zA-Z#][^\]]*\]")


def _visible(markup: str) -> int:
    """Printed width of a markup string, tags excluded."""
    from rich.cells import cell_len

    return cell_len(_MARKUP_TAG.sub("", markup))


def _sigil_style(i: int, t: Theme) -> str:
    """Brightest at the eye and falling away, so the mark reads centre-out."""
    d = abs(i - (len(_SIGIL) - 1) / 2)
    return t.accent if d < 3 else (t.primary if d < 6 else t.border)


# The sigil cut to three rows: the star's four rays and the eye, a dot where
# the spiral is.
_MARK = (
    " ⢄ ⣀⣸⣇⣀ ⡠ ",
    "⠶⠶⣹ ⠰⠆ ⣏⠶⠶",
    " ⠊ ⠉⢹⡏⠉ ⠑ ",
)

_DOTS = (
    (0, 0, 0x01), (0, 1, 0x02), (0, 2, 0x04), (1, 0, 0x08),
    (1, 1, 0x10), (1, 2, 0x20), (0, 3, 0x40), (1, 3, 0x80),
)  # fmt: skip


def _halved(art: tuple[str, ...]) -> tuple[str, ...]:
    """Braille art at half its size: a dot is kept where any of the 2×2 dots
    under it is ink, which keeps a thin ray where an average loses it."""
    ink = set()
    for cy, row in enumerate(art):
        for cx, ch in enumerate(row):
            v = ord(ch) - 0x2800
            if 0 < v <= 0xFF:
                for dx, dy, bit in _DOTS:
                    if v & bit:
                        ink.add(((cx * 2 + dx) // 2, (cy * 4 + dy) // 2))
    h = (len(art) * 4 + 1) // 2
    w = (max(map(len, art)) * 2 + 1) // 2
    rows = []
    for cy in range(0, h, 4):
        row = ""
        for cx in range(0, w, 2):
            v = sum(b for dx, dy, b in _DOTS if (cx + dx, cy + dy) in ink)
            row += chr(0x2800 + v) if v else " "
        rows.append(row.rstrip())
    while rows and not rows[-1]:
        rows.pop()
    width = max(map(len, rows))
    return tuple(r.ljust(width) for r in rows)


_EYE = _halved(_SIGIL)


def _art_style(i: int, n: int, t: Theme) -> str:
    """`_sigil_style`'s centre-out fade at any height."""
    d = abs(i - (n - 1) / 2) * 20 / max(n, 1)
    if d < 3:
        return t.accent
    return t.primary if d < 6 or n < 6 else t.border


def banner_card(
    t: Theme, title: str, art: tuple[str, ...], rows: list[str]
) -> None:
    """The opening screen as a card: the mark on the left, the rows beside it,
    a rule with the title on top and one below."""
    from rich.text import Text

    from yvsai.ui import caps

    c = console()
    cols = width()
    aw = max(map(len, art))
    gap = 3
    cells = [Text.from_markup(r) for r in rows]
    top = max(0, (len(art) - len(cells)) // 2)
    body = []
    for i in range(max(len(art), top + len(cells))):
        j = i - top
        body.append(
            (
                art[i] if i < len(art) else "",
                cells[j] if 0 <= j < len(cells) else Text(""),
            )
        )
    widest = max((cell.cell_len for _a, cell in body), default=0)
    box = min(cols, 4 + aw + gap + widest)
    inner = box - 4
    c.print(
        f"[{t.border}]"
        f"{caps.rule(caps.CAPS[0], title, '━', caps.CAPS[1], box)}[/]",
        no_wrap=True,
        overflow="crop",
    )
    for i, (a, cell) in enumerate(body):
        line = Text(f"{caps.RAIL} ", style=t.border)
        line.append(f"{a:<{aw}}", style=_art_style(i, len(art), t))
        line.append(" " * gap)
        line.append_text(cell)
        line.truncate(inner + 2, overflow="ellipsis")
        line.pad_right(inner + 2 - line.cell_len)
        line.append(f" {caps.RAIL}", style=t.border)
        c.print(line, no_wrap=True, overflow="crop")
    c.print(
        f"[{t.border}]{caps.rule(caps.CAPS[2], '', '━', caps.CAPS[3], box)}[/]",
        no_wrap=True,
        overflow="crop",
    )


def banner(
    t: Theme,
    rows: list[tuple[str, str]] | None = None,
    subtitle: str = "",
    title: str = "yvsai",
) -> None:
    """Sigil, wordmark and the boot readout, so the machine state is visible
    before you type."""
    c = console()
    cols = width()
    if cols < _WORD_W + 4:
        c.print(f"[{t.accent}]{t.icon} {title}[/] [{t.muted}]{subtitle}[/]")
        return

    # Sized on the art, not on the longest readout line.
    if cols < _ART_W + 2:
        for i, ln in enumerate(_WORDMARK):
            col = t.accent if i < 3 else (t.primary if i < 6 else t.border)
            c.print(f"[{col}]{ln}[/]")
        if subtitle:
            c.print(f"  [{t.muted}]{subtitle}[/]")
        if rows:
            c.print()
            for label, value in rows:
                # Cropped, like the boxed layout: at sixty
                # columns the GPU row wrapped onto a second
                # line, the one thing a banner row may never
                # do.
                head = f"[{t.muted}]{label:<8}[/] " if label else ""
                c.print(
                    f"  {head}{value}",
                    no_wrap=True,
                    overflow="crop",
                )
        return

    # Boxed, and built as rich Text rather than markup strings.
    from rich.text import Text

    from yvsai.ui import caps

    right: list[Text] = []
    if subtitle:
        right.append(Text(subtitle, style=t.muted))
        right.append(Text(""))
    for label, value in rows or []:
        cell = Text(f"{label:<10} " if label else "", style=t.muted)
        cell.append_text(Text.from_markup(value))
        right.append(cell)

    # The box hugs its content. Drawn at the terminal's width it left a
    # third of a wide screen empty inside the rails.
    nw = len(_WORDMARK)
    body: list[tuple[str, int, Text]] = []
    for i in range(max(len(_SIGIL), nw + 1 + len(right))):
        art = _SIGIL[i] if i < len(_SIGIL) else ""
        if i < nw:
            col = t.accent if i < 3 else (t.primary if i < 6 else t.border)
            body.append((art, _WORD_GUTTER, Text(_WORDMARK[i], style=col)))
        else:
            j = i - nw - 1
            body.append(
                (
                    art,
                    _ROWS_GUTTER,
                    right[j] if 0 <= j < len(right) else Text(""),
                )
            )
    box = min(cols, max(pad + cell.cell_len for _a, pad, cell in body) + 4)
    inner = box - 4  # a rail and a space at each edge
    c.print(
        f"[{t.border}]"
        f"{caps.rule(caps.CAPS[0], title, '━', caps.CAPS[1], box)}[/]",
        no_wrap=True,
        overflow="crop",
    )
    for i, (art, pad, cell) in enumerate(body):
        line = Text(f"{caps.RAIL} ", style=t.border)
        line.append(f"{art:<{pad}}", style=_sigil_style(i, t))
        line.append_text(cell)
        line.truncate(inner + 2, overflow="ellipsis")
        line.pad_right(inner + 2 - line.cell_len)
        line.append(f" {caps.RAIL}", style=t.border)
        c.print(line, no_wrap=True, overflow="crop")
    c.print(
        f"[{t.border}]{caps.rule(caps.CAPS[2], '', '━', caps.CAPS[3], box)}[/]",
        no_wrap=True,
        overflow="crop",
    )
