"""A selection in the transcript: what a drag highlights, and the text a
release copies.
"""

from __future__ import annotations

import re
import unicodedata

from yvsai.ui import find, opener

# What opens a rail row and closes a fold.
_GUTTER = "┆"
_MORE = "⋯"
_ANSWER = "▎"
# The cells every transcript row is drawn in from the left.
MARGIN = 2
# A rule drawn across a row, and the caps the chrome draws rules with.
_RULE = set("─━═┄┈╌▔▁◢◣◤◥ ")


def _is_mark(ch: str) -> bool:
    """A glyph that opens a rail row: a symbol, not a letter or digit."""
    return bool(ch) and unicodedata.category(ch)[0] in "S" or ch in "◍⧫✗✵◈"


class Selection:
    def __init__(self) -> None:
        self.anchor: tuple[int, int] | None = None
        self.head: tuple[int, int] | None = None
        self.dragging = False
        self.moved = False
        self.text = ""
        self._seen: dict[int, str] = {}

    @property
    def active(self) -> bool:
        return (
            self.anchor is not None
            and self.head is not None
            and self.anchor != self.head
        )

    def begin(self, y: int, x: int) -> bool:
        """A press."""
        was = self.active
        self.anchor = self.head = (y, x)
        self.dragging, self.moved = True, False
        self.text, self._seen = "", {}
        return was

    def extend(self, y: int, x: int) -> bool:
        """The pointer moved with the button down."""
        if not self.dragging or self.head == (y, x):
            return False
        self.head = (y, x)
        ay, ax = self.anchor
        if y != ay or abs(x - ax) > 1:
            self.moved = True
        return True

    def clear(self) -> bool:
        was = self.active or self.dragging
        self.anchor = self.head = None
        self.dragging = self.moved = False
        self.text, self._seen = "", {}
        return was

    def showing(self, get_line, count: int) -> bool:
        """A blank row matches a blank row anywhere and paints nothing, so it
        never counts."""
        if not self.active:
            return False
        for r, was in self._seen.items():
            if not 0 <= r < count:
                continue
            text = "".join(
                f[1] for f in get_line(r) if "ZeroWidthEscape" not in f[0]
            )
            if text != was:
                continue
            lo, hi = self._cols(r, len(text))
            if hi > lo and text[lo:hi].strip():
                return True
        return False

    def span(self) -> tuple[tuple[int, int], tuple[int, int]] | None:
        """(first cell, last cell), both included, in reading order."""
        if not self.active:
            return None
        a, b = sorted((self.anchor, self.head))
        return a, b

    def _cols(self, r: int, n: int) -> tuple[int, int]:
        (r0, c0), (r1, c1) = self.span()
        lo = c0 if r == r0 else 0
        hi = c1 + 1 if r == r1 else n
        return max(0, lo), max(0, min(hi, n))

    def finish(self, get_line, count: int, sources=None) -> str:
        """The release: read the selected rows once and keep the text."""
        from yvsai.ui import codeblock

        sources = sources or {}
        self.dragging = self.moved = False
        sp = self.span()
        if sp is None:
            self.clear()
            return ""
        (r0, _), (r1, _) = sp
        rows = []
        for r in range(max(0, r0), min(r1, count - 1) + 1):
            frags = get_line(r)
            text, tids = opener.cells(frags)
            # `in`: the baked prefix merges neighbouring fragments
            # of one style, so a link's token and the marker can
            # share one.
            soft = any(
                "ZeroWidthEscape" in f[0] and _SOFT_BODY in f[1] for f in frags
            )
            self._seen[r] = text
            lo, hi = self._cols(r, len(text))
            src = sources.get(r)
            if isinstance(src, codeblock.Cap):
                # A frame's cap is no text, and stands where a
                # blank line would between the block and the
                # prose round it.
                rows.append(("", [], 0, 0, False, False))
                continue
            if isinstance(src, codeblock.Row):
                full = find.plain(src.full)
                # Selected to the row's drawn end means to the
                # line's end: what the frame cropped is still
                # the line.
                if hi >= len(text) and full.startswith(text):
                    text, hi = full, len(full)
                    tids = tids + [None] * (len(full) - len(tids))
                if src.gutter:
                    code = text[max(lo, src.gutter) : hi]
                    rows.append(
                        (code, [None] * len(code), 0, len(code), False, True)
                    )
                    continue
            rows.append((text, tids, lo, hi, soft, False))
        self.text = unseen(compose(rows))
        return self.text

    def lines(self, get_line):
        """`get_line` with the selection laid on the rows it covers."""
        sp = self.span()
        if sp is None:
            return get_line
        (r0, _), (r1, _) = sp
        seen = self._seen

        def get(i: int) -> list:
            frags = get_line(i)
            if not r0 <= i <= r1:
                return frags
            text = "".join(
                f[1] for f in frags if "ZeroWidthEscape" not in f[0]
            )
            if seen and seen.get(i) != text:
                return frags
            lo, hi = self._cols(i, len(text))
            if hi <= lo:
                return frags
            return find._lay(frags, [(lo, hi, "reverse")])

        return get


# The marker's body as prompt_toolkit hands it over: the text between \x01 and
# \x02, which is what a ZeroWidthEscape fragment carries.
_SOFT_BODY = "yvs:wrap"


def _clean(piece: str, whole_row: bool) -> tuple[str, bool]:
    """One row's selected text without the chrome."""
    s = piece.rstrip()
    rail = False
    head = s.lstrip()
    if head.startswith(_GUTTER):
        rail = True
        head = head[len(_GUTTER) :].lstrip(" ")
        if len(head) > 1 and _is_mark(head[0]) and head[1] == " ":
            head = head[2:]
        s = head
    elif head.startswith(_ANSWER + " "):
        s = s[: len(s) - len(head)] + head[2:]
    if s.endswith(_MORE):
        s = s[: -len(_MORE)].rstrip()
    if rail:
        s = re.sub(r" {3,}", "  ", s)
    if s and all(ch in _RULE for ch in s) and whole_row:
        return "", rail
    if whole_row and s.strip() and s.strip()[0] in "◢◣◤◥":
        return "", rail
    return s, rail


def unseen(text: str) -> str:
    """`text` without the characters a terminal draws as nothing: the format
    characters (a bidi override or isolate, a zero-width space, a soft hyphen)
    and the line and paragraph separators."""
    import unicodedata

    if text.isascii():
        return text
    return "".join(
        ch for ch in text if unicodedata.category(ch) not in ("Cf", "Zl", "Zp")
    )


def compose(rows: list[tuple]) -> str:
    lines: list[list] = []  # [text, rail, from_column_zero, code]
    joining = None  # how the previous row continues into this one
    for i, row in enumerate(rows):
        text, tids, lo, hi, soft = row[:5]
        if len(row) > 5 and row[5]:
            lines.append([text[lo:hi], False, False, True])
            joining = None
            continue
        piece = text[lo:hi]
        whole = lo == 0
        s, rail = _clean(piece, whole)
        if joining is not None and lines:
            prev = lines[-1]
            body = s.lstrip(" ")
            prev[0] = prev[0].rstrip(" ") + joining + body
        elif s or not lines or lines[-1][0]:
            lines.append([s, rail, whole, False])
        last = i == len(rows) - 1
        joining = None
        if soft and not last and hi >= len(text.rstrip()):
            nxt = rows[i + 1]
            a = tids[len(text.rstrip()) - 1] if text.rstrip() else None
            first = len(nxt[0]) - len(nxt[0].lstrip(" "))
            b = nxt[1][first] if first < len(nxt[1]) else None
            joining = "" if a is not None and a == b else " "
    # The transcript draws every row two cells in (`render.width`'s hook
    # subtracts them), and the copy leaves that margin behind
    out = []
    for text, rail, whole, code in lines:
        if whole and not rail and not code:
            lead = len(text) - len(text.lstrip(" "))
            text = text[min(lead, MARGIN) :]
        out.append(text.rstrip())
    while out and not out[-1]:
        out.pop()
    while out and not out[0]:
        out.pop(0)
    return "\n".join(out)
