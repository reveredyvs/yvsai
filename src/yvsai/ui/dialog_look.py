"""What a picker looks like: rows, values and the frame, as fragments."""

from __future__ import annotations

from collections.abc import Sequence

from yvsai.ui import dialog as D

F = list[tuple[str, str]]

POINTER = "❯ "
# The widest a value column gets, whatever a text value holds.
VALUE_CELLS = 24
GAP = "  "
CHEVRON = "›"
ELLIPSIS = "…"

DESC = "class:picker.desc"


def cells(text: str) -> int:
    from yvsai.ui.render import visible_len

    return visible_len(str(text))


def crop(text: str, n: int) -> str:
    return D._crop(text, n)


def pad(text: str, n: int) -> str:
    return D._pad(text, n)


def word_cut(text: str, n: int) -> str:
    """`text` cut to `n` cells at the last whole word, with no ellipsis: for a
    cut that something else already marks."""
    text = str(text)
    if cells(text) <= n:
        return text
    head = crop(text, n + 1)[:-1]
    cut = head.rsplit(" ", 1)[0] if " " in head.strip() else head
    return cut.rstrip(" ,;:—-")


def crop_mid(text: str, n: int) -> str:
    """`text` in `n` cells, its middle given up: a path keeps where it starts
    and its file name, which is the part a user reads."""
    if cells(text) <= n:
        return text
    if n <= 1:
        return ELLIPSIS[:n]
    tail_room = (n - 1) * 2 // 3
    head_room = n - 1 - tail_room
    head, used = "", 0
    for ch in text:
        w = cells(ch)
        if used + w > head_room:
            break
        head += ch
        used += w
    tail, used = "", 0
    for ch in reversed(text):
        w = cells(ch)
        if used + w > tail_room:
            break
        tail = ch + tail
        used += w
    return head + ELLIPSIS + tail


def _a_path(text: str) -> bool:
    return " " not in text and (text.startswith(("/", "~/")) or "/" in text)


def crop_left(text: str, n: int) -> str:
    text = str(text)
    if cells(text) <= n:
        return text
    if n <= 1:
        return ELLIPSIS[:n]
    out: list[str] = []
    used = 0
    for ch in reversed(text):
        w = cells(ch)
        if used + w > n - 1:
            break
        out.append(ch)
        used += w
    return ELLIPSIS + "".join(reversed(out))


# -- the frame -----------------------------------------------------------


# The fewest cells a subtitle is drawn in beside the title.
SUB_MIN = 8


def top_rule(
    title: str,
    subtitle: str,
    crumbs: Sequence[str],
    cols: int,
    rim=None,
) -> F:
    """`┌╴Title╶─╴subtitle╶──┐`, and a level down the path of pages in place of
    the title (`Settings › Sandbox`), cut from the left."""
    name = " › ".join(D.one_line(c) for c in crumbs if c) or D.one_line(title)
    sub = D.one_line(subtitle)
    room = max(0, cols - 6)
    name = crop_left(name, room)
    left = room - cells(name) - 3
    sub = crop(sub, left) if sub and left >= SUB_MIN else ""
    out: F = [("class:rule", "┌╴"), ("class:picker.title", name)]
    out.append(("class:rule", "╶"))
    if sub:
        out += [
            ("class:rule", "─╴"),
            ("class:picker.sub", sub),
            ("class:rule", "╶"),
        ]
    used = sum(cells(t) for _s, t in out)
    n = max(0, cols - used - 1)
    tail = rim(n) if callable(rim) else [("class:card.rim", "─" * n + "┐")]
    return out + list(tail)


def framed(frags: F, inner: int) -> F:
    """One line inside the frame: `│ ` and ` │` round `frags`, padded to
    `inner` cells."""
    return D.Dialog._framed(frags, inner)


def floor(cols: int) -> F:
    """The frame's floor, `└──┘` in the shade a card's floor wears, as
    `Dialog._body` draws it under the key line."""
    return [("class:card.shade", "└" + "─" * max(0, cols - 2) + "┘")]


def tab_row(names: Sequence[str], active: int, inner: int) -> F:
    """The tabs on a row of their own, the one you are on reversed."""
    chips = [f" {D.one_line(n)} " for n in names]
    start = 0
    while (
        start < active and sum(cells(c) + 1 for c in chips[start:]) + 2 > inner
    ):
        start += 1
    out: F = []
    used = 0
    if start:
        out.append((DESC, ELLIPSIS + " "))
        used += 2
    for i in range(start, len(chips)):
        c = chips[i]
        w = cells(c)
        if used + w > inner:
            break
        style = "class:picker.tab.on" if i == active else "class:picker.tab"
        out.append((style, c))
        used += w
        if used < inner:
            out.append(("", " "))
            used += 1
    return out


def sentence(text: str, inner: int, rows: int = 2) -> list[str]:
    """`text` in up to `rows` rows of `inner` cells, the last ending in an
    ellipsis where something was cut."""
    text = D.one_line(text)
    out: list[str] = []
    line = ""
    words = text.split()
    for i, w in enumerate(words):
        nxt = w if not line else f"{line} {w}"
        if cells(nxt) <= inner:
            line = nxt
            continue
        if line:
            out.append(line)
        line = w
        if len(out) == rows:
            out[-1] = crop(out[-1] + " " + " ".join(words[i:]), inner)
            return out
    if line:
        out.append(line)
    return [crop(ln, inner) for ln in out[:rows]]


def code_rows(text: str, inner: int) -> list[str]:
    """A line of code as rows of `inner` cells, every character kept and none
    added: cut by cells where it is wider than the row, never with an ellipsis.
    """
    line = D.code_line(text)
    if cells(line) <= inner:
        return [line]
    out: list[str] = []
    row, used = "", 0
    for ch in line:
        w = cells(ch)
        if used + w > inner and row:
            out.append(row)
            row, used = "", 0
        row += ch
        used += w
    if row:
        out.append(row)
    return out


def paragraphs(text: str, inner: int) -> list[str]:
    """`text` wrapped to `inner` cells whole, a blank row between its
    paragraphs, and a word wider than the row broken by cells."""
    out: list[str] = []
    for para in str(text or "").replace("\r\n", "\n").split("\n\n"):
        words = D.one_line(para).split()
        if not words:
            continue
        if out:
            out.append("")
        line = ""
        for w in words:
            while cells(w) > inner:
                head = crop(w, inner)[:-1] or w[:1]
                if line:
                    out.append(line)
                    line = ""
                out.append(head)
                w = w[len(head) :]
            nxt = w if not line else f"{line} {w}"
            if cells(nxt) <= inner:
                line = nxt
            else:
                out.append(line)
                line = w
        if line:
            out.append(line)
    return out


# -- a row ---------------------------------------------------------------

# What a value not read yet is.
_READ = object()


def _valued(kind: str) -> bool:
    """The kinds that have a value to read."""
    return kind in (D.TOGGLE, D.CHOICE, D.NUMBER, D.TEXT, D.PICK)


def value_cell(row: D.Row, highlighted: bool, v=_READ) -> str:
    """What the row's value looks like: a switch's dot and word, a choice's
    value with ‹ › only while highlighted, a check on the pick in force."""
    kind = row.kind
    if not _valued(kind):
        return ""
    if v is _READ:
        v = row.value()
    if kind == D.TOGGLE:
        return ("● " if v else "○ ") + row.shown(v)
    if kind in (D.CHOICE, D.NUMBER):
        shown = row.shown(v)
        return f"‹ {shown} ›" if highlighted else f"  {shown}"
    if kind == D.TEXT:
        return row.shown(v)
    check = "✓" if row.get is not None and v else ""
    if highlighted and row.dial is not None:
        level = dial_level(row)
        if level:
            return f"{check} ‹ {level} ›".strip()
    return check


# The cells a dial's value takes on the highlighted row, reserved on every row
# so the column does not move as the highlight does: `✓ ‹ minimal ›`.
DIAL_CELLS = 13


def dial_level(row: D.Row) -> str:
    """The highlighted row's dial as it reads: the level in force as the dial
    shows it, or "" where the dial has no levels (a model that does not think)
    or cannot be read."""
    dial = row.dial
    if dial is None:
        return ""
    try:
        if not list(dial.values()):
            return ""
        cur = dial.get()
        return D.one_line(dial.show(cur) if dial.show else cur)
    except Exception:  # noqa: BLE001
        return ""


def dial_style(row: D.Row) -> str:
    """The dial's level in its heat role, as `/think`'s slider wears it."""
    dial = row.dial
    try:
        role = dial.role(dial.get()) if dial is not None and dial.role else ""
    except Exception:  # noqa: BLE001
        role = ""
    return f"class:heat.{role}.pick" if role else "class:picker.value"


def suffix(row: D.Row) -> str:
    """`›` on a row that opens a page, `…` on one that opens a field, and
    nothing on a row that is off: Enter there only says why, so a `›` would
    promise a page that never opens."""
    if row.off:
        return ""
    if row.page is not None or row.acts:
        return CHEVRON
    if row.kind == D.TEXT:
        return ELLIPSIS
    return ""


def desc_cell(
    row: D.Row, receipts: dict, errors: dict, v=_READ
) -> tuple[str, str]:
    """The column beside the value: an error, a receipt, why the row is off, a
    default the value differs from, or the row's own words."""
    if row.key in errors:
        return f"✗ {D.one_line(errors[row.key])}", "class:picker.err"
    if row.key in receipts:
        return f"↳ {D.one_line(receipts[row.key])}", DESC
    if row.off:
        return f"· {_capital(D.one_line(row.off))}", DESC
    if (
        row.kind in (D.TOGGLE, D.CHOICE, D.NUMBER, D.TEXT)
        and row.has_default()
    ):
        if (row.value() if v is _READ else v) != row.default:
            return f"default: {row.shown(row.default)}", DESC
    return D.one_line(row.tail or row.said()), DESC


def _capital(text: str) -> str:
    """A reason as a sentence: it stands under a capitalised label, and "·
    nothing to forget" there read as a fragment."""
    return text[:1].upper() + text[1:]


def _meta(row: D.Row) -> str:
    m = row.meta
    if callable(m):
        try:
            m = m()
        except Exception:  # noqa: BLE001
            m = ""
    return D.one_line(m or "")


def _has_meta(row: D.Row) -> bool:
    return bool(row.meta)


def _heading(rows: Sequence[D.Row], i: int, first: int) -> str:
    """The group heading drawn above row `i`, where one is: at the first row of
    a group, and at the top of the window for a group that began above it."""
    g = rows[i].group
    if not g:
        return ""
    if i == first or rows[i - 1].group != g:
        return g
    return ""


def height(rows: Sequence[D.Row], i: int, first: int) -> int:
    """Lines row `i` takes when `first` is the top of the window: its heading,
    itself, and its meta line with the blank after it."""
    h = 1
    if _heading(rows, i, first):
        h += 1
    if _has_meta(rows[i]):
        h += 2
    return h


def one(_rows, _i: int, _first: int) -> int:
    """The height of a line that is one line: a value or an act."""
    return 1


def _drawn(rows, a: int, b: int, n_total: int, size) -> int:
    """Lines rows[a..b] take, with a marker above where rows are cut off there
    and one below where rows are cut off past `b`."""
    lines = sum(size(rows, i, a) for i in range(a, b + 1))
    return lines + (1 if a > 0 else 0) + (1 if b < n_total - 1 else 0)


def window(
    rows: Sequence, sel: int, off: int, n: int, size=None
) -> tuple[int, int]:
    """The first and the last row drawn in `n` lines with `sel` in view,
    starting from `off` and moving only as far as the highlight needs."""
    size = size or height
    total = len(rows)
    if total == 0:
        return 0, -1
    sel = max(0, min(sel, total - 1))
    off = max(0, min(off, sel))
    while True:
        last = off
        while last + 1 < total and (
            _drawn(rows, off, last + 1, total, size) <= n
        ):
            last += 1
        if sel <= last or off >= sel:
            break
        off += 1
    while (
        off > 0
        and last == total - 1
        and _drawn(rows, off - 1, last, total, size) <= n
    ):
        off -= 1
    return off, last


def row_lines(
    rows: Sequence[D.Row],
    sel: int,
    off: int,
    n: int,
    inner: int,
    *,
    receipts: dict,
    errors: dict,
    label_cells: int,
    look=None,
) -> list[F]:
    """The rows in view as lines of fragments, at most `n` of them and each at
    most `inner` cells."""
    if not rows:
        return []
    off, last = window(rows, sel, off, n)
    shown = range(off, last + 1)
    room = inner - cells(POINTER)
    lw = max(1, min(label_cells, room // 2))
    got = {
        i: rows[i].value() if _valued(rows[i].kind) else None for i in shown
    }
    vals = {
        i: value_cell(rows[i], rows[i].dial is None or i == sel, got[i])
        for i in shown
    }
    vw = max((cells(v) for v in vals.values()), default=0)
    if any(rows[i].dial is not None for i in shown):
        vw = max(vw, DIAL_CELLS)
    # A long text value (a list of paths) would otherwise widen the column
    # for every row; it is cut where its column ends instead.
    vw = min(vw, room // 3, VALUE_CELLS)
    sw = 2 if any(suffix(rows[i]) for i in shown) else 0
    out: list[F] = []
    if off > 0:
        out.append([(DESC, crop(f"  ↑ {off} more", inner))])
    for i in shown:
        r = rows[i]
        here = i == sel
        head = _heading(rows, i, off)
        if head:
            out.append([("class:picker.group", crop(D.one_line(head), inner))])
        label = D.one_line(r.label)
        value = vals[i] if here else value_cell(r, False, got[i])
        sfx = suffix(r)
        desc, dstyle = desc_cell(r, receipts, errors, got[i])
        line: F = [("class:picker.ptr", POINTER) if here else ("", "  ")]
        used = cells(POINTER)
        lab = pad(label, lw) if (vw or sw or desc) else crop(label, lw)
        lstyle = "class:picker.label.on" if here else "class:picker.label"
        line += _lit(look if here else None, lab, lstyle)
        used += cells(lab)
        if vw:
            line += [("", GAP)] + _value_frags(r, here, value, vw)
            used += cells(GAP) + vw
        end = inner - sw
        if desc and used + cells(GAP) < end:
            room = end - used - cells(GAP)
            # Beside a field's `…` a cut description stops on a
            # word, or the row ended "Und… …".
            text = (
                word_cut(desc, room - 1)
                if sfx == ELLIPSIS and cells(desc) > room
                else crop(desc, room)
            )
            line += [("", GAP), (dstyle, text)]
            used += cells(GAP) + cells(text)
        if sfx:
            line += [("", " " * max(0, inner - used - 1)), (DESC, sfx)]
        out.append(_trim(line, inner))
        if _has_meta(r):
            mstyle = "class:picker.meta.on" if here else "class:picker.meta"
            out.append([("", "  "), (mstyle, crop(_meta(r), inner - 2))])
            out.append([("", "")])
    if last < len(rows) - 1:
        out.append([(DESC, crop(f"  ↓ {len(rows) - 1 - last} more", inner))])
    return out[:n] if len(out) > n else out


def _value_frags(r: D.Row, here: bool, value: str, vw: int) -> F:
    """The value column: a check in the "on" colour, a dial's level in its
    heat, anything else plain."""
    if here and r.dial is not None and "‹" in value:
        check, _, rest = value.partition("‹")
        out: F = []
        if check.strip():
            out.append(("class:picker.on", check))
        out.append((dial_style(r), "‹" + rest))
        return out + [("", " " * max(0, vw - cells(value)))]
    vstyle = "class:picker.on" if value == "✓" else "class:picker.value"
    return [(vstyle, pad(value, vw))]


def _trim(line: F, inner: int) -> F:
    """The line without trailing blanks, and never past `inner` cells."""
    out: F = []
    used = 0
    for style, t in line:
        w = cells(t)
        if used + w > inner:
            t = crop(t, inner - used)
            out.append((style, t))
            break
        out.append((style, t))
        used += w
    while out and not out[-1][1].strip():
        out.pop()
    if out and out[-1][1] != out[-1][1].rstrip():
        out[-1] = (out[-1][0], out[-1][1].rstrip())
    return out


def nothing(placeholder: str, query: str) -> str:
    """The empty search in words: 'No settings match "zzz"'."""
    noun = ""
    p = D.one_line(placeholder)
    if p.lower().startswith("search ") and p.endswith("…"):
        noun = p[len("search ") : -1].strip()
    q = crop(D.one_line(query), 30)
    if noun:
        return f'No {noun} match "{q}"'
    return f'Nothing matches "{q}"'


def _lit(look, text: str, style: str) -> F:
    """The highlighted label: a cell at a time while a shimmer crosses it
    (`slider.Look.word`), else one fragment."""
    words = text.rstrip(" ")
    lit = look.word(words, "accent") if (look is not None and words) else None
    if not lit:
        return [(style, text)]
    rest = text[len(words) :]
    return lit + ([(style, rest)] if rest else [])


def item_lines(
    items: Sequence[tuple],
    sel: int,
    off: int,
    n: int,
    inner: int,
    *,
    current=None,
    default=None,
    unset=None,
    look=None,
) -> list[F]:
    """A row's values or its acts, one a line: `✓` on the value in force,
    `default` beside the default where that is another."""
    if not items:
        return []
    off, last = window(items, sel, off, n, one)
    out: list[F] = []
    if off > 0:
        out.append([(DESC, crop(f"  ↑ {off} more", inner))])
    for i in range(off, last + 1):
        value, label = items[i][0], items[i][1]
        here = i == sel
        line: F = [("class:picker.ptr", POINTER) if here else ("", "  ")]
        lstyle = "class:picker.label.on" if here else "class:picker.label"
        lab = D.one_line(label)
        mark = ""
        if current is not unset and value is not unset:
            try:
                if value == current:
                    mark = "✓"
            except Exception:  # noqa: BLE001
                mark = ""
        word = ""
        if default is not unset and value is not unset:
            try:
                if value == default and value != current:
                    word = "default"
            except Exception:  # noqa: BLE001
                word = ""
        room = inner - cells(POINTER)
        lw = room - (4 if mark else 0) - (cells(word) + 2 if word else 0)
        line += _lit(look if here else None, crop(lab, max(1, lw)), lstyle)
        if mark:
            line += [("", GAP), ("class:picker.on", mark)]
        if word:
            line += [("", GAP), (DESC, word)]
        out.append(_trim(line, inner))
    if last < len(items) - 1:
        out.append([(DESC, crop(f"  ↓ {len(items) - 1 - last} more", inner))])
    return out


# -- the key line --------------------------------------------------------


def _esc(depth: int, searching: bool) -> tuple[str, str]:
    if searching:
        return ("Esc", "to clear")
    if depth > 1:
        return ("Esc", "to go back")
    return ("Esc", "to close")


def _row_keys(row: D.Row) -> list[tuple[str, str]]:
    """What ←/→, Space and Enter do on `row`, as `Dialog.step`, `space` and
    `enter` do it."""
    out: list[tuple[str, str]] = []
    kind = row.kind
    makes = kind == D.PICK and row.line is not None
    if row.dial is not None:
        name = D.one_line(row.dial.name)
        out.append(("←/→", f"for {name}" if name else "to change"))
    elif kind == D.TOGGLE:
        out.append(("Space", "to switch"))
    elif kind == D.NUMBER or (kind == D.CHOICE and len(row.values) <= D.LONG):
        out.append(("←/→", "to change"))
    if row.key == D.BACK and row.line is None:
        out.append(("Enter", "to go back"))
    elif row.run is not None:
        out.append(("Enter", "to select"))
    elif row.page is not None and not makes:
        out.append(("Enter", "to open"))
    elif kind == D.TOGGLE:
        pass
    elif kind in (D.CHOICE, D.NUMBER):
        out.append(("Enter", "for every value"))
    elif kind == D.TEXT:
        out.append(("Enter", "to edit"))
    elif row.acts:
        out.append(("Enter", "for its actions"))
    elif kind == D.PICK:
        out.append(("Enter", "to choose"))
    else:
        out.append(("Enter", "to run"))
    if makes and row.page is not None:
        out.append(("→", "for its page"))
    return out


def keys_for(
    kind: str,
    row: D.Row | None,
    *,
    depth: int,
    searching: bool,
    tabs: int,
    complete: bool = False,
) -> list[tuple[str, str]]:
    """The panel draws them and the status line says the same words."""
    if kind == D.FIELD:
        out = [("Tab", "to complete")] if complete else []
        return [*out, ("Enter", "to send"), ("Esc", "to cancel")]
    out = [("↑/↓", "to navigate")]
    if kind == D.VALUES:
        out.append(("Enter", "to choose"))
    elif kind == D.ACTS:
        out.append(("Enter", "to run"))
    elif row is not None and not row.off:
        out += _row_keys(row)
    if tabs > 1 and kind in (D.LIST, D.DETAIL):
        out.append(("Tab", "for the next tab"))
    out.append(_esc(depth, searching))
    return out


_SHORT_KEY = {
    "↑/↓": "↑↓",
    "←/→": "←→",
    "Enter": "⏎",
    "Esc": "esc",
    "Space": "space",
    "Tab": "tab",
    "PgUp/PgDn": "pgup/pgdn",
}
_SHORT_WORD = {
    "to navigate": "move",
    "for every value": "values",
    "for the next tab": "next",
    "to scroll": "scroll",
}


def _word(words: str, short: dict | None = None) -> str:
    if short and words in short:
        return short[words]
    if words in _SHORT_WORD:
        return _SHORT_WORD[words]
    parts = words.split()
    return parts[-1] if parts else ""


def key_line(
    pairs: Sequence[tuple[str, str]], inner: int, short: dict | None = None
) -> str:
    """The pairs as one line of at most `inner` cells: the full words, else
    each key with one word, else the keys alone."""
    forms = [
        " · ".join(f"{k} {w}" for k, w in pairs),
        " · ".join(
            f"{_SHORT_KEY.get(k, k)} {_word(w, short)}" for k, w in pairs
        ),
        " · ".join(_SHORT_KEY.get(k, k) for k, _w in pairs),
    ]
    for form in forms:
        if cells(form) <= inner:
            return form
    return crop(forms[-1], inner)


# -- a detail page and a field -------------------------------------------

RULE = "╌"


def detail_lines(page: D.Page, inner: int) -> list[F]:
    """A detail page's words, above its actions: its facts as bold keys with
    their values in one column, a paragraph, a bulleted section ("Parameters":
    a name, a muted type, "(required)")."""
    parts: list[list[F]] = []
    facts = [(D.one_line(k), D.one_line(v)) for k, v in page.facts or ()]
    if facts:
        kw = min(max(cells(k) for k, _v in facts), max(1, inner // 3))
        parts.append(
            [
                [
                    ("class:picker.fact", pad(k, kw)),
                    ("", GAP),
                    (
                        "class:picker.label",
                        (crop_mid if _a_path(v) else crop)(
                            v, inner - kw - cells(GAP)
                        ),
                    ),
                ]
                for k, v in facts
            ]
        )
    if D.one_line(page.about):
        parts.append([[(DESC, ln)] for ln in sentence(page.about, inner, 3)])
    if D.one_line(page.text):
        # The page's own words, every one of them: a long page scrolls
        # (`Dialog._list_lines`), so nothing here is cut to fit.
        parts.append(
            [
                [("class:picker.label", ln)]
                for ln in paragraphs(page.text, inner)
            ]
        )
    if page.section:
        head, items = page.section
        lines: list[F] = [
            [("class:picker.group", crop(D.one_line(head), inner))]
        ]
        for item in items:
            name, kind, needed = (*tuple(item), "", False)[:3]
            words = D.one_line(kind)
            if needed:
                words = f"{words} (required)".strip()
            line: F = [("class:picker.label", f"  ● {D.one_line(name)}")]
            if words:
                line += [("", " "), (DESC, words)]
            lines.append(line)
        parts.append(lines)
    if page.code:
        rule: F = [(DESC, RULE * inner)]
        parts.append(
            [
                rule,
                *[
                    [("class:picker.value", row)]
                    for c in page.code
                    for row in code_rows(c, inner)
                ],
                rule,
            ]
        )
    out: list[F] = []
    for part in parts:
        if out:
            out.append([])
        out += [_trim(ln, inner) for ln in part]
    if out:
        out.append([])
    return out


def completion_lines(
    pairs: Sequence[tuple[str, str]],
    sel: int,
    off: int,
    n: int,
    inner: int,
) -> list[F]:
    """A field's completions under it: the text and a muted word for what it
    is, `❯` on the one Tab would take."""
    if not pairs:
        return []
    off, last = window(pairs, max(0, sel), off, n, one)
    tw = min(max(cells(D.one_line(t)) for t, _d in pairs), inner // 2)
    out: list[F] = []
    if off > 0:
        out.append([(DESC, crop(f"  ↑ {off} more", inner))])
    for i in range(off, last + 1):
        text, what = D.one_line(pairs[i][0]), D.one_line(pairs[i][1])
        here = i == sel
        line: F = [("class:picker.ptr", POINTER) if here else ("", "  ")]
        style = "class:picker.label.on" if here else "class:picker.label"
        line.append((style, pad(text, tw) if what else crop(text, tw)))
        if what:
            line += [("", GAP), (DESC, what)]
        out.append(_trim(line, inner))
    if last < len(pairs) - 1:
        out.append([(DESC, crop(f"  ↓ {len(pairs) - 1 - last} more", inner))])
    return out
