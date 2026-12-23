"""Find in the conversation: the bar ^F opens, and the marks it leaves."""

from __future__ import annotations

import re
from bisect import bisect_left, bisect_right
from itertools import accumulate
from typing import NamedTuple

from prompt_toolkit.buffer import Buffer
from prompt_toolkit.filters import Condition
from prompt_toolkit.layout import HSplit, VSplit, Window
from prompt_toolkit.layout.containers import ConditionalContainer
from prompt_toolkit.layout.controls import (
    BufferControl,
    FormattedTextControl,
)
from prompt_toolkit.layout.dimension import Dimension as D

from yvsai.ui import caps, colours

_ESCAPE = re.compile(
    r"\x1b\[[0-9;]*[\s\S]?|\x9b[0-9;]*[\s\S]?|\x1b[\s\S]?|\x01[^\x02]*\x02?"
)
# A cursor-forward, which the reader draws as spaces; only a row that may hold
# one pays for a callback per escape.
_FORWARD = re.compile(r"(?:\x1b\[|\x9b)[0-9;]*C")
_MARKERS = ("\x1b", "\x9b", "\x01")

# Under this many rows the bar is one row even with nothing else up: three rows
# of chrome are a fifth of a fourteen-row screen.
BOX_ROWS = 20


def _odd(m: re.Match) -> str:
    """Any escape but a plain colour: nothing, except a cursor-forward, which
    the reader draws as that many spaces."""
    s = m.group()
    if s.endswith("C") and (s.startswith("\x1b[") or s.startswith("\x9b")):
        body = s[2:-1] if s[0] == "\x1b" else s[1:-1]
        return " " * min(int(body.split(";")[0] or 0), 9999)
    return ""


def plain(raw: str) -> str:
    """The text of one transcript row as prompt_toolkit draws it."""
    if not any(c in raw for c in _MARKERS):
        return raw
    if _FORWARD.search(raw):
        return _ESCAPE.sub(_odd, raw)
    return _ESCAPE.sub("", raw)


class Hit(NamedTuple):
    """One match."""

    key: tuple[int, int, int, int]
    row: int | None
    c0: int
    c1: int
    at: int
    fold: int | None


class Find:
    """The bar, its buffer and the hits."""

    def __init__(self, screen) -> None:
        self.screen = screen
        self.is_open = False
        self.current: int | None = None
        self.searches = 0
        self._ix: _Index | None = None
        self._offs: list[int] = []  # where each hit starts in `_ix.hay`
        self._where: dict | None = None  # (line, part, row) -> entry
        self._len = 0  # the query's length, which every hit has
        self._folded = 0  # how many hits sit in folded blocks
        self._query = ""
        self._opened: dict[int, tuple] = {}
        # The block the current hit is in, taken when the hit is chosen
        # off a fresh index
        self._here = None
        # raw row -> its plain text and that lowered.
        self._plain: dict[str, tuple[str, str]] = {}
        self._quiet = False
        self.buffer = Buffer(multiline=False)
        self.buffer.on_text_changed += self._changed
        self.control = BufferControl(buffer=self.buffer)
        self.window = Window(
            content=self.control,
            height=D.exact(1),
            dont_extend_height=True,
        )
        self.container = self._build()

    # -- the bar -------------------------------------------------------

    @property
    def query(self) -> str:
        return self.buffer.text

    def focused(self) -> bool:
        try:
            return self.screen.app.layout.current_control is self.control
        except Exception:  # noqa: BLE001
            return False

    def boxed(self) -> bool:
        """The box the mockup draws, or one row when the screen has no three
        rows to give: a panel, a card or the `?` overlay up, or a short
        terminal."""
        s = self.screen
        if s.height() < BOX_ROWS:
            return False
        return not (
            s._aside is not None
            or s._appr is not None
            or s._ask is not None
            or s._secret is not None
            or s._help
            or s._palette_open()
        )

    def label(self) -> str:
        """What the rule says: where you are, and what is folded."""
        if not self.query:
            return "type to find"
        n = len(self._offs)
        if not n:
            return "no match"
        folded = self._folded
        if self.current is None:
            return f"{folded} in folds"
        out = f"{self.current + 1} of {n}"
        if folded:
            out += f" · {folded} in folds"
        return out

    def _build(self):
        boxed = Condition(self.boxed)
        width = self.screen.width

        def rule():
            return [
                (
                    "class:rule",
                    caps.rule(
                        caps.CAPS[0],
                        "find",
                        "━",
                        caps.CAPS[1],
                        width(),
                        extra=self.label(),
                    ),
                )
            ]

        def floor():
            return [
                (
                    "class:rule",
                    caps.rule(caps.CAPS[2], "", "━", caps.CAPS[3], width()),
                )
            ]

        def lead():
            return [("class:prompt", " ❯ " if self.boxed() else " find ❯ ")]

        def lead_width() -> int:
            return 3 if self.boxed() else 8

        def count():
            from yvsai.ui.render import visible_len

            room = max(0, width() - lead_width() - 12)
            text = self.label()
            while text and visible_len(text) + 2 > room:
                text = text[:-1]
            return [("class:rule", f" {text} " if text else "")]

        def count_width() -> int:
            from yvsai.ui.render import visible_len

            frags = count()
            return visible_len(frags[0][1]) if frags else 0

        one = Window(
            content=FormattedTextControl(rule),
            height=D.exact(1),
            dont_extend_height=True,
        )
        last = Window(
            content=FormattedTextControl(floor),
            height=D.exact(1),
            dont_extend_height=True,
        )
        return HSplit(
            [
                ConditionalContainer(one, filter=boxed),
                VSplit(
                    [
                        Window(
                            content=FormattedTextControl(lead),
                            width=lambda: D.exact(lead_width()),
                            height=D.exact(1),
                        ),
                        self.window,
                        ConditionalContainer(
                            Window(
                                content=FormattedTextControl(count),
                                width=lambda: D.exact(count_width()),
                                height=D.exact(1),
                            ),
                            filter=~boxed,
                        ),
                    ],
                    height=D.exact(1),
                ),
                ConditionalContainer(last, filter=boxed),
            ]
        )

    def open(self) -> None:
        s = self.screen
        if not self.is_open:
            self.is_open = True
            s.slots["bar"].append(self.container)
        try:
            s._focus(self.window)
        except Exception:  # noqa: BLE001
            pass
        s.invalidate()

    def close(self) -> None:
        """Take the bar and the marks away."""
        if not self.is_open:
            return
        s = self.screen
        self._refold(self._here)
        self._opened.clear()
        self._here = None
        self.is_open = False
        self._offs, self._folded, self.current = [], 0, None
        self._ix = None
        self._plain.clear()
        self._quiet = True
        try:
            self.buffer.reset()
        finally:
            self._quiet = False
        if self.container in s.slots["bar"]:
            s.slots["bar"].remove(self.container)
        s._restore_focus()
        s.invalidate()

    # -- searching ----------------------------------------------------

    @property
    def hits(self) -> _Hits:
        return _Hits(self)

    def _changed(self, _buf=None) -> None:
        if self._quiet or not self.is_open:
            return
        self._search()
        self.current = self._nearest(drawn_only=True)
        hit = self._note_here()
        if hit is not None:
            self._scroll_to(hit)
        self.screen.invalidate()

    def _live(self, blk) -> bool:
        return self.screen.transcript.blocks.get(blk.anchor) is blk

    def _note_here(self) -> Hit | None:
        """The current hit, and the block it is in remembered as a block."""
        hit = self._current_hit()
        fold = hit.fold if hit is not None else None
        tr = self.screen.transcript
        self._here = tr.blocks.get(fold) if fold is not None else None
        return hit

    def _index(self) -> _Index:
        """The conversation as one string, built when the buffer changed."""
        tr = self.screen.transcript
        seen = (tr.version, tr.cuts)
        if self._ix is not None and self._ix.seen == seen:
            return self._ix
        cache = self._plain
        if len(cache) > 60_000:
            cache.clear()
        get = cache.get
        texts: list[str] = []
        lows: list[str] = []
        meta: list[tuple] = []
        drawn: list[int] = []
        folds: list[int] = []
        mark, show = meta.append, drawn.append
        put_text, put_low = texts.append, lows.append

        def put(raw: str) -> None:
            got = get(raw)
            if got is None:
                text = plain(raw)
                low = text.lower()
                if len(low) != len(text):
                    # A few letters lower to two (İ to i̇),
                    # which would move every column after
                    # them: those stay as they are.
                    low = "".join(
                        c.lower() if len(c.lower()) == 1 else c for c in text
                    )
                got = cache[raw] = (text, low)
            put_text(got[0])
            put_low(got[1])

        with tr._lock:
            seen = (tr.version, tr.cuts)
            row = 0
            for i, line in enumerate(tr.lines):
                blk = tr.blocks.get(i)
                if blk is None:
                    if line == "\x00drop":
                        continue
                    for k, r in enumerate(line.split("\n")):
                        show(len(texts))
                        put(r)
                        mark((i, 0, k, row, row, None))
                        row += 1
                    continue
                if blk.render() == "\x00drop":
                    continue
                if blk.kind != "result" or blk.collapsed:
                    top = row
                    for k, r in enumerate(blk.header().split("\n")):
                        show(len(texts))
                        put(r)
                        mark((i, 0, k, row, row, None))
                        row += 1
                if blk.collapsed:
                    # An escape holds no newline, so the
                    # body stripped whole is its rows
                    # stripped one by one.
                    folds.append(len(texts))
                    put("\n".join(blk.lines))
                    mark((i, 1, None, None, top, i))
                    continue
                # What is drawn under the head: an edit shown
                # short draws its first rows, not its whole
                # fold.
                for k, r in enumerate("\n".join(blk.shown()).split("\n")):
                    show(len(texts))
                    put(r)
                    mark((i, 1, k, row, row, i))
                    row += 1
        starts = list(accumulate((len(t) + 1 for t in texts), initial=0))
        starts.pop()
        hay, low = "\n".join(texts), "\n".join(lows)
        self._ix = _Index(seen, hay, low, starts, meta, drawn, folds)
        self._where = None
        return self._ix

    def _search(self) -> None:
        """Find every hit of the query, as offsets into the index."""
        self.searches += 1
        ix = self._index()
        if self._opened:
            self._opened = {
                k: v for k, v in self._opened.items() if self._live(v[0])
            }
        q = self.buffer.text
        self._query = q
        offs: list[int] = []
        if q:
            hay = ix.hay if q != q.lower() else ix.low
            step = len(q)
            find = hay.find
            j = find(q)
            while j >= 0:
                offs.append(j)
                j = find(q, j + step)
        self._offs, self._len = offs, len(q)
        self._folded = sum(
            bisect_left(offs, ix.starts[r] + len(ix.text(r)))
            - bisect_left(offs, ix.starts[r])
            for r in ix.folds
        )

    def _hit(self, n: int) -> Hit:
        ix, off = self._ix, self._offs[n]
        r = bisect_right(ix.starts, off) - 1
        i, part, k, row, at, fold = ix.meta[r]
        s0 = ix.starts[r]
        if k is None:
            # Inside a folded body: which of its rows, and where in
            # it.
            k = ix.hay.count("\n", s0, off)
            s0 = ix.hay.rfind("\n", s0, off) + 1 or s0
        c0 = off - s0
        return Hit((i, part, k, c0), row, c0, c0 + self._len, at, fold)

    def _view(self) -> tuple[int, int]:
        """The top row of the view and its height, as last drawn."""
        s = self.screen
        info = getattr(s.body, "render_info", None)
        if info is not None:
            return info.vertical_scroll, max(1, info.window_height)
        h = max(1, s.height() - 5)
        return max(0, s.transcript.rendered_lines - h), h

    def _in_fold(self, off: int) -> bool:
        ix = self._ix
        r = bisect_right(ix.starts, off) - 1
        return ix.meta[r][3] is None

    def _nearest(self, drawn_only: bool) -> int | None:
        """The hit nearest where you are looking: the first at or below the top
        of the view, else the nearest above it."""
        offs, ix = self._offs, self._ix
        if not offs or ix is None:
            return None
        top, _h = self._view()
        start = (
            ix.starts[ix.drawn[top]] if top < len(ix.drawn) else len(ix.hay)
        )
        n = bisect_left(offs, start)
        for m in range(n, len(offs)):
            if not (drawn_only and self._in_fold(offs[m])):
                return m
        for m in range(n - 1, -1, -1):
            if not (drawn_only and self._in_fold(offs[m])):
                return m
        return None

    def _current_hit(self) -> Hit | None:
        if self.current is None or not (0 <= self.current < len(self._offs)):
            return None
        return self._hit(self.current)

    def _index_of(self, key) -> int | None:
        """The hit at `key`, or the nearest one on the same row."""
        ix, offs = self._ix, self._offs
        if ix is None:
            return None
        if self._where is None:
            self._where = {
                (m[0], m[1], m[2] if m[2] is not None else -1): n
                for n, m in enumerate(ix.meta)
            }
        i, part, k, col = key
        r = self._where.get((i, part, k))
        if r is not None:
            s0, end = ix.starts[r], ix.starts[r] + len(ix.text(r))
        else:
            r = self._where.get((i, part, -1))
            if r is None:
                return None
            # Row `k` of a folded body: walk to it.
            s0 = ix.starts[r]
            for _ in range(k):
                j = ix.hay.find("\n", s0, ix.starts[r] + len(ix.text(r)))
                if j < 0:
                    return None
                s0 = j + 1
            nl = ix.hay.find("\n", s0)
            end = nl if nl >= 0 else len(ix.hay)
        a = bisect_left(offs, s0)
        b = bisect_left(offs, end)
        if a == b:
            return None
        return min(range(a, b), key=lambda m: abs(offs[m] - s0 - col))

    # -- moving -------------------------------------------------------

    def next(self) -> None:
        self._move(1)

    def previous(self) -> None:
        self._move(-1)

    def _move(self, step: int) -> None:
        if not self.is_open:
            return
        tr = self.screen.transcript
        seen = self._ix.seen if self._ix is not None else (-1, -1)
        if (tr.version, tr.cuts) != seen:
            cut = tr.cuts != seen[1]
            here = self._current_hit()
            self._search()
            # A trim or a clear moves every line, so a key from
            # before one names other text: start again from the
            # view.
            got = None if (cut or here is None) else self._index_of(here.key)
            self.current = got
        if not self._offs:
            self.current = None
            self.screen.invalidate()
            return
        if self.current is None:
            i = self._nearest(drawn_only=False)
            i = 0 if i is None else i
        else:
            i = (self.current + step) % len(self._offs)
        self._go(self._hit(i).key)

    def _refold(self, keep) -> bool:
        """Fold again what this bar opened, but the block `keep`; leave alone a
        block the user folded or opened since, and one that is no longer on the
        buffer."""
        tr = self.screen.transcript
        moved = False
        for k, (blk, prior) in list(self._opened.items()):
            if blk is keep:
                continue
            del self._opened[k]
            if self._live(blk) and not blk.collapsed:
                tr.toggle(blk)
                blk.reopened = prior
                moved = True
        return moved

    def _go(self, key) -> None:
        tr = self.screen.transcript
        n = self._index_of(key)
        if n is None:
            return
        target = self._hit(n)
        blk = tr.blocks.get(target.fold) if target.fold is not None else None
        moved = self._refold(blk)
        if target.row is None and blk is not None and blk.collapsed:
            self._opened[id(blk)] = (blk, blk.reopened)
            tr.toggle(blk)
            moved = True
        if moved:
            self._search()
            n = self._index_of(key)
        self.current = n
        hit = self._note_here()
        if hit is not None:
            self._scroll_to(hit)
        self.screen.invalidate()

    def _scroll_to(self, hit: Hit) -> None:
        """Put the hit a third of the way down the view, unless it is already
        on screen with room around it."""
        s = self.screen
        row = hit.row if hit.row is not None else hit.at
        top, h = self._view()
        # Pinned either way: a turn streaming under the bar would
        # otherwise carry the view, and the hit, off the screen.
        s._follow = False
        if top <= row < top + h:
            s.body.vertical_scroll = top
            return
        s.body.vertical_scroll = max(0, min(row - h // 3, s._max_scroll()))

    # -- the frame ----------------------------------------------------

    def lines(self, get_line):
        """`get_line` with the marks laid on the rows that carry one."""
        if not self.is_open or not self._offs or self._ix is None:
            return get_line
        t = self.screen.theme
        bare = colours.detect() is colours.Depth.NONE
        mark = f"bg:{t.hit} underline"
        now = f"bg:{t.hit_now} {t.user} bold underline"
        if bare:
            now += " reverse"
        ix, offs, cur, q, n_q = (
            self._ix,
            self._offs,
            self.current,
            self._query,
            self._len,
        )
        exact = q != q.lower()

        def get(i: int) -> list:
            frags = get_line(i)
            if i >= len(ix.drawn):
                return frags
            r = ix.drawn[i]
            s0 = ix.starts[r]
            a = bisect_left(offs, s0)
            b = bisect_left(offs, s0 + len(ix.text(r)))
            if a == b:
                return frags
            text = "".join(
                f[1] for f in frags if "ZeroWidthEscape" not in f[0]
            )
            keep = []
            for m in range(a, b):
                c0 = offs[m] - s0
                got = text[c0 : c0 + n_q]
                if got == q or (not exact and got.lower() == q):
                    keep.append((c0, c0 + n_q, now if m == cur else mark))
            return _lay(frags, keep) if keep else frags

        return get


class _Index(NamedTuple):
    """The conversation as the search reads it."""

    seen: tuple[int, int]
    hay: str
    low: str
    starts: list[int]
    meta: list[tuple]
    drawn: list[int]
    folds: list[int]

    def text(self, r: int) -> str:
        end = self.starts[r + 1] - 1 if r + 1 < len(self.starts) else None
        return self.hay[self.starts[r] : end]


class _Hits:
    """`Find.hits`: a sequence made as it is read, so a query with a hundred
    thousand hits costs a hundred thousand integers and no more."""

    def __init__(self, find: Find) -> None:
        self._find = find

    def __len__(self) -> int:
        return len(self._find._offs)

    def __getitem__(self, n: int) -> Hit:
        if not -len(self) <= n < len(self):
            raise IndexError(n)
        return self._find._hit(n % len(self))

    def __iter__(self):
        return (self._find._hit(n) for n in range(len(self)))

    def __eq__(self, other) -> bool:
        return list(self) == list(other)


def _lay(frags: list, spans: list[tuple[int, int, str]]) -> list:
    """Cut fragments at the spans' columns and add each span's style."""
    out = []
    pos = 0
    spans = sorted(spans)
    for frag in frags:
        style, text = frag[0], frag[1]
        rest = frag[2:]
        if "ZeroWidthEscape" in style or not text:
            out.append(frag)
            continue
        end = pos + len(text)
        cut = pos
        for c0, c1, extra in spans:
            if c1 <= cut or c0 >= end:
                continue
            a, b = max(c0, cut), min(c1, end)
            if a > cut:
                out.append((style, text[cut - pos : a - pos], *rest))
            out.append((f"{style} {extra}", text[a - pos : b - pos], *rest))
            cut = b
        if cut < end:
            out.append((style, text[cut - pos :], *rest))
        pos = end
    return out
