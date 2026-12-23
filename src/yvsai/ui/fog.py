"""The fog: where a turn's work goes."""

from __future__ import annotations

import re

from dataclasses import dataclass

from yvsai.ui.render import _ESCAPES, esc, visible_len
from yvsai.ui.theme import Theme

GUTTER = "  ┆ "
VERB_W = 7
# The most the result may take. Past this it stops being a summary and starts
# being a second column of prose.
RESULT_MAX = 24
RESULT_MIN = 10


@dataclass(frozen=True, slots=True)
class Row:
    """What a fog row is made of, and all that is kept of it."""

    mark: str
    verb: str
    arg: str = ""
    result: str = ""
    # Prose crops at the tail; an identifier elides in the middle.
    prose: bool = False
    # A batch's stem that stopped short of what its calls differ in, and
    # says so with a closing ` …`: `cd /tmp/w && python3 -c …`.
    stem: bool = False


# --------------------------------------------------------------------------
# Cells, not codepoints.


_CONTROL = re.compile(r"[\r\n\t]+")
_OTHER = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]")


def _flat(s: str) -> str:
    """`s` with every run of line breaks and tabs as one space, and every other
    control character and escape sequence gone."""
    s = _ESCAPES.sub("", str(s or ""))
    return _OTHER.sub("", _CONTROL.sub(" ", s))


def _cut(s: str, cells: int) -> str:
    """`s` cropped to at most `cells` cells, whole glyphs only."""
    if cells <= 0:
        return ""
    if visible_len(s) <= cells:
        return s
    out, used = [], 0
    for ch in s:
        w = visible_len(ch)
        if used + w > cells:
            break
        out.append(ch)
        used += w
    return "".join(out)


def _elide(text, cells: int) -> str:
    """Middle-elide to at most `cells` CELLS."""
    s = str(text or "")
    if cells <= 0:
        return ""
    if visible_len(s) <= cells:
        return s
    if cells <= 3:
        # No room for two ends and a marker.
        out, used = [], 0
        for ch in reversed(s):
            w = visible_len(ch)
            if used + w > cells:
                break
            out.append(ch)
            used += w
        return "".join(reversed(out))
    keep = cells - 1  # one cell for the ellipsis
    head = keep // 2
    tail_cells = keep - head
    front = _cut(s, head)
    back, used = [], 0
    for ch in reversed(s):
        w = visible_len(ch)
        if used + w > tail_cells:
            break
        back.append(ch)
        used += w
    return front + "…" + "".join(reversed(back))


def _crop_stem(text: str, cells: int) -> str:
    """A cut stem in `cells`: whole words from the front, then ` …`."""
    s = str(text or "")
    if visible_len(s) <= cells:
        return s
    words = (s[:-2] if s.endswith(" …") else s).split(" ")
    out = ""
    for w in words:
        nxt = f"{out} {w}" if out else w
        if visible_len(nxt) + 2 > cells:
            break
        out = nxt
    if out and visible_len(out) + 2 >= cells // 2:
        return out + " …"
    return _elide(s, cells)


def _open_quote(s: str) -> int:
    """Where the quote still open at the end of `s` opened, or -1."""
    at, q, i = -1, "", 0
    while i < len(s):
        c = s[i]
        if q:
            if c == q:
                q, at = "", -1
            elif c == "\\" and q == '"':
                i += 1
        elif c == "\\":
            i += 1
        elif c == '"' or (c == "'" and (i == 0 or s[i - 1] in " \t=(:,")):
            q, at = c, i
        i += 1
    return at if q else -1


def _crop_tail(text: str, cells: int) -> str:
    """Keep the opening, and say with `…` that it goes on."""
    s = str(text or "")
    if cells <= 0:
        return ""
    if visible_len(s) <= cells:
        return s
    return _cut(s, cells - 1).rstrip() + "…"


class Prose(str):
    """A tool header that is a sentence, not an identifier."""

    __slots__ = ()


def _crop_words(text: str, cells: int) -> str:
    """`text` in at most `cells` cells, cut after a whole word with `…`."""
    s = str(text or "")
    if cells <= 0:
        return ""
    if visible_len(s) <= cells:
        return s
    head = _cut(s, cells - 1)
    if not s[len(head) : len(head) + 1].isspace():
        space = head.rfind(" ")
        if space > 0 and visible_len(head[:space]) >= (cells - 1) // 2:
            head = head[:space]
    return head.rstrip(" ,;:·—-").rstrip() + "…"


def names(items, show: int = 3) -> str:
    """A list of names as a user writes one: `a, b, c +2`."""
    got = [" ".join(str(x).split()) for x in items or []]
    got = [x for x in got if x]
    if len(got) <= show:
        return ", ".join(got)
    return ", ".join(got[:show]) + f" +{len(got) - show}"


def _pad(s: str, cells: int) -> str:
    """Left-aligned in exactly `cells` cells."""
    s = _cut(s, cells)
    return s + " " * (cells - visible_len(s))


def _rpad(s: str, cells: int) -> str:
    """Right-aligned in exactly `cells` cells, so the column lines up."""
    s = _cut(s, cells)
    return " " * (cells - visible_len(s)) + s


def fields(cols: int) -> tuple[int, int]:
    """(argument width, result width) for a terminal this wide."""
    lead = len(GUTTER) + 2 + VERB_W + 1
    res = max(RESULT_MIN, min(RESULT_MAX, (cols - lead) // 3))
    arg = max(8, cols - lead - res)
    return arg, res


# Where the parts of a row meet: the band's own separator, the one a batch stem
# and a fallback row already join with.
SEP = " · "


_MARKDOWN_LEAD = re.compile(r"^\s*(?:#{1,6}|[-*+>]|\d+[.)])\s+")


def lead_words(text: str) -> str:
    """The opening words of a piece of writing, for a row: its first line with
    any text, the markdown that opens a line and marks a word (`## `, `- `,
    `**`, backticks) taken off, since a row says words."""
    for ln in str(text or "").splitlines():
        line = _MARKDOWN_LEAD.sub("", _flat(ln))
        line = line.replace("**", "").replace("__", "").replace("`", "")
        if line.strip():
            return line.strip()
    return ""


def name_list(value) -> list[str] | None:
    """A `names` argument as the names it meant, or None for a shape that means
    none."""
    if value is None or value == "":
        return []
    if isinstance(value, str):
        return [value.strip()] if value.strip() else []
    if not isinstance(value, (list, tuple)):
        return None
    got = [v.strip() for v in value if isinstance(v, str) and v.strip()]
    return got if got or not value else None


def _parts(row: Row, cols: int) -> tuple[str, str, int, int]:
    """The elided argument and padded result, and the two field widths."""
    arg_w, res_w = fields(cols)
    # One line, by contract.
    if not row.arg:
        arg = ""
    elif isinstance(row.arg, Prose):
        arg = _crop_words(_flat(row.arg), arg_w - 1)
    elif row.prose:
        arg = _crop_tail(_flat(row.arg), arg_w - 1)
    elif row.stem:
        arg = _crop_stem(_flat(row.arg), arg_w - 1)
    else:
        arg = _elide(_flat(row.arg), arg_w - 1)
    # The result elides too, and from the middle, for the same reason the
    # argument does.
    res = _shed(_flat(row.result), res_w) if row.result else ""
    return arg, res, arg_w, res_w


_OKS = re.compile(r" · \d+ ✓")


def _shed(result: str, cells: int) -> str:
    """The result fitted to `cells`: a batch count sheds its successes before
    anything is elided."""
    if visible_len(result) <= cells:
        return result
    short = _OKS.sub("", result, count=1).replace("  ", " ")
    if short != result and visible_len(short) <= cells:
        return short
    return _elide(result, cells)


def plain(row: Row, cols: int) -> str:
    """The row as text, exactly `cols` wide."""
    arg, res, arg_w, res_w = _parts(row, cols)
    body = (
        f"{GUTTER}{_pad(row.mark, 1)} {_pad(row.verb, VERB_W)} "
        f"{_pad(arg, arg_w)}{_rpad(res, res_w)}"
    )
    # Pad or crop to exactly cols, in cells.
    n = visible_len(body)
    if n > cols:
        return _cut(body, cols)
    return body + " " * (cols - n)


def markup(row: Row, t: Theme, cols: int) -> str:
    """The same row as rich markup."""
    arg, res, arg_w, res_w = _parts(row, cols)
    # The mark carries state as a SHAPE; the colour only agrees with it.
    colour = {
        "◍": t.muted,
        "◜": t.muted,
        "◝": t.muted,
        "◞": t.muted,
        "◟": t.muted,
        "✵": t.muted,
        "✗": t.error,
        "⟐": t.accent,
        "✦": t.accent,  # a notice: a lesson, a page, a draft
        "⚠": t.warn,  # a queued sudo request
    }.get(row.mark, t.ok)
    return (
        f"[{t.border}]{GUTTER}[/][{colour}]{_pad(row.mark, 1)}[/] "
        f"[{t.muted}]{esc(_pad(row.verb, VERB_W))}[/] "
        f"[{t.text}]{esc(_pad(arg, arg_w))}[/]"
        f"[{t.muted}]{esc(_rpad(res, res_w))}[/]"
    )


# Tools whose display name does not simply lowercase into the column.
_VERBS = {
    "Message user": "Notify",
    "Install timer": "Timer",
    "Install MCP server": "Server",
    "Install plugin": "Plugin",
    # Three names longer than the column, which the crop cut mid-word:
    # `Schedul`, `Telegra`, and `Sign` for a sign-in.
    "Schedule": "Cron",
    "Telegram": "Phone",
    "Sign in to MCP server": "Sign in",
}


class Batch:
    """Consecutive calls of one tool, as rows."""

    __slots__ = ("verb", "arg", "n", "_calls", "_rows")

    def __init__(self, verb: str, arg: str = "") -> None:
        self.verb = verb
        self.arg = arg
        self.n = 0
        # (argument, ok, summary) per call, in the order they happened.
        self._calls: list[tuple[str, bool, str, str]] = []
        self._rows: list[Row] = []

    def add(
        self,
        *,
        ok: bool,
        summary: str = "",
        mark: str = "",
        denied: bool = False,
    ) -> None:
        self.n += 1
        self._calls.append((self.arg, ok, summary, mark or "", denied))
        self._recount()

    def _recount(self) -> None:
        """The rows, rebuilt."""
        out: list[Row] = []
        oks = sum(1 for c in self._calls if c[1])
        marks = {c[3] for c in self._calls if c[3]}
        own = marks.pop() if len(marks) == 1 else ""
        denied = sum(1 for c in self._calls if c[4])
        bad = len(self._calls) - oks - denied
        if len(self._calls) == 1:
            arg, ok, summary, mk, _dn = self._calls[0]
            self._rows = [
                Row(
                    mark=(mk or "⧫") if ok else "✗",
                    verb=self.verb,
                    arg=arg,
                    result=summary,
                )
            ]
            return
        result = f"{len(self._calls)} calls · {oks} ✓"
        if bad:
            result += f"  {bad} ✗"
        if denied:
            result += f"  {denied} denied"
        # The fold marker every other fold in the program carries.
        result += " ⋯"
        stem, cut = self._stem()
        out.append(
            Row(
                mark="✗" if (bad or denied) else (own or "⧫"),
                verb=self.verb,
                arg=stem,
                result=result,
                stem=cut,
            )
        )
        # Named, and counted only for an exact repeat.
        fails: dict[tuple[str, str], int] = {}
        for arg, ok, summary, _mk, _dn in self._calls:
            if not ok:
                fails[(arg, summary)] = fails.get((arg, summary), 0) + 1
        for (arg, text), count in fails.items():
            out.append(
                Row(
                    mark="✗",
                    verb="",
                    arg=arg,
                    result=f"{text}  ×{count}" if count > 1 else text,
                )
            )
        self._rows = out

    def stem(self) -> str:
        """What the collapsed row says was worked on."""
        return self._stem()[0]

    def _stem(self) -> tuple[str, bool]:
        """(the stem, whether it stopped short and ends ` …`)."""
        args = [a for a, _o, _s, _m, _d in self._calls]
        pre = args[0]
        for a in args[1:]:
            while pre and not a.startswith(pre):
                pre = pre[:-1]
        pre = pre.rstrip(" -|&")

        def word(c: str) -> bool:
            return c.isalnum() or c == "_"

        # A prefix that stops inside a word names a token nobody wrote:
        # two ranges of one file shared `render.py:1`, a line neither
        # of them read.
        if pre and word(pre[-1]):
            if any(len(a) > len(pre) and word(a[len(pre)]) for a in args):
                while pre and word(pre[-1]):
                    pre = pre[:-1]
        pre = re.sub(r":[\d-]*$", "", pre).rstrip(" -|&:·,")
        if (quote := _open_quote(pre)) >= 0:
            if pre[quote + 1 :].strip():
                pre += "…" + pre[quote]
                return (pre, False) if len(pre) >= 12 else (args[0], False)
            head = pre[:quote]
            if head and not head[-1].isspace():
                head = head[: head.rfind(" ") + 1]
            head = head.rstrip(" -|&:·,")
            if len(head) < 12:
                return args[0], False
            return f"{head} …", True
        verbs = []
        for a in args:
            rest = a[len(pre) :].strip(" |&;").split()
            if rest and rest[0] not in verbs and rest[0].isalpha():
                verbs.append(rest[0])
        if len(pre) < 12:
            return args[0], False
        if verbs:
            return f"{pre} · {', '.join(verbs[:3])}", False
        return pre, False

    def detail(self) -> list[Row]:
        """Every call, in order."""
        return [
            Row(mark="⧫" if ok else "✗", verb="", arg=arg, result=summary)
            for arg, ok, summary, _mk, _dn in self._calls
        ]

    def rows(self) -> list[Row]:
        """The rows this batch draws."""
        return self._rows


def verb_for(display: str) -> str:
    """A tool's name as a column entry, at most VERB_W."""
    if display in _VERBS:
        return _VERBS[display]
    parts = (display or "Tool").strip().split()
    word = parts[0] if parts else "Tool"
    word = word.split("_")[0] or word
    return (word[:1].upper() + word[1:])[:VERB_W]
