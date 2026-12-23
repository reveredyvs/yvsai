"""A settings change, as one rail row."""

from __future__ import annotations

from dataclasses import dataclass

from yvsai.ui import fog
from yvsai.ui.render import esc, visible_len
from yvsai.ui.theme import Theme

MARK = "⚙"
VERB = "Set"
ARROW = " → "
# The most the OLD value may take.
OLD_CELLS = 20


@dataclass(frozen=True, slots=True)
class Set:
    """What a Set row is made of, kept per row so a resize redraws it: the
    name, both values already in words, and the note."""

    name: str
    old: str
    new: str
    tail: str = ""
    # Drawn in the error tone: a change that takes a guard away (yolo). The
    # words say it too so NO_COLOR loses nothing.
    loud: bool = False


def word(v, unit: str = "", words: dict | None = None) -> str:
    """A value the way a user says it."""
    if words and not isinstance(v, bool):
        try:
            if v in words:
                return str(words[v])
        except TypeError:  # an unhashable value names no sentinel
            pass
    if isinstance(v, bool):
        return "on" if v else "off"
    if v is None or (isinstance(v, str) and not v.strip()):
        return "empty"
    if isinstance(v, (int, float)):
        if isinstance(v, float):
            text = f"{v:,.6g}" if abs(v) >= 1000 else f"{v:.6g}"
        else:
            text = f"{v:,}"
        if not unit:
            return text
        # A symbol sits on the number; a word is spaced from it.
        return f"{text}{unit}" if unit in ("s", "%") else f"{text} {unit}"
    return fog._flat(str(v)).strip() or "empty"


def _bounded(text: str, cells: int) -> str:
    """`text` held to `cells`, cut on a word where there is one."""
    if visible_len(text) <= cells:
        return text
    cut = fog._cut(text, cells - 1)
    if " " in cut.strip():
        cut = cut.rstrip().rsplit(" ", 1)[0]
    return cut.rstrip() + "…"


def _parts(row: Set, cols: int) -> tuple[str, str, str, int, int]:
    """(head, new value, result, argument width, result width), the head being
    `name old → `."""
    arg_w, res_w = fog.fields(cols)
    if not row.tail:
        # Nothing to say in the result column, so the value may use it:
        # the column lines up results, and this row has none to line
        # up.
        arg_w, res_w = arg_w + res_w, 0
    name = fog._flat(row.name)
    old = _bounded(fog._flat(row.old), OLD_CELLS)
    head = f"{name}  {old}{ARROW}"
    room = arg_w - 1 - visible_len(head)
    if room >= 4:
        new = fog._elide(fog._flat(row.new), room)
    else:
        # Too narrow for the head and a value: the whole thing at the
        # tail, which keeps the name
        head = fog._crop_tail(f"{head}{fog._flat(row.new)}", arg_w - 1)
        new = ""
    res = fog._elide(fog._flat(row.tail), res_w) if row.tail else ""
    return head, new, res, arg_w, res_w


def plain(row: Set, cols: int) -> str:
    """The row as text, exactly `cols` cells wide."""
    head, new, res, arg_w, res_w = _parts(row, cols)
    body = (
        f"{fog.GUTTER}{MARK} {fog._pad(VERB, fog.VERB_W)} "
        f"{fog._pad(head + new, arg_w)}{fog._rpad(res, res_w)}"
    )
    n = visible_len(body)
    return fog._cut(body, cols) if n > cols else body + " " * (cols - n)


def markup(row: Set, t: Theme, cols: int) -> str:
    """The same row as rich markup, from the same parts as plain()."""
    head, new, res, arg_w, res_w = _parts(row, cols)
    pad = " " * max(0, arg_w - visible_len(head + new))
    hot = t.error if row.loud else t.accent
    note = t.error if row.loud else t.muted
    if new:
        name, _, rest = head.partition("  ")
        old = rest[: -len(ARROW)] if rest.endswith(ARROW) else rest
        arg = (
            f"[{t.text}]{esc(name)}[/]  [{t.muted}]{esc(old)}{ARROW}[/]"
            f"[{hot}]{esc(new)}[/]"
        )
    else:
        arg = f"[{t.text}]{esc(head)}[/]"
    return (
        f"[{t.border}]{fog.GUTTER}[/][{hot}]{MARK}[/] "
        f"[{t.muted}]{esc(fog._pad(VERB, fog.VERB_W))}[/] "
        f"{arg}{pad}[{note}]{esc(fog._rpad(res, res_w))}[/]"
    )


def line(row: Set, t: Theme, cols: int) -> str:
    """The row as ANSI, for the line buffer and the resize re-bake."""
    from yvsai.ui import render

    return render._render_to_line(markup(row, t, cols))


def draw(
    name: str,
    old: str,
    new: str,
    t: Theme,
    tail: str = "",
    then=None,
    loud: bool = False,
):
    """Draw one Set row on the rail, and `then()` under it."""
    from yvsai.ui import render

    def now() -> None:
        render.end_batch()
        render.group("trail")
        row = Set(str(name), str(old), str(new), str(tail or ""), loud)
        tr = render._transcript
        idx = tr.mark() if tr is not None else -1
        render.console().print(
            markup(row, t, render.width()), no_wrap=True, overflow="crop"
        )
        if idx >= 0:
            tr.remember(idx, row)
        if then is not None:
            then()

    if render._live is not None:
        render._after_call.append(now)
        return
    now()
