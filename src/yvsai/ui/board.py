"""The agent board: every agent of this session's tree and every terminal in
this folder, grouped by what each needs from you.
"""

from __future__ import annotations

import os
import threading
import time
from dataclasses import dataclass

from prompt_toolkit.layout import Window
from prompt_toolkit.layout.controls import UIContent, UIControl
from prompt_toolkit.mouse_events import MouseEventType

from yvsai.core import agentboard
from yvsai.ui import caps

# From this many columns the brief sits beside the list; below, under it.
TWO_PANES = 110
LIST_SHARE = 0.56
# The floor between two reads while it is up.
REFRESH_S = 1.0

_now = time.monotonic


def current(screen):
    """The board on this screen, or None."""
    over = (getattr(screen, "slots", None) or {}).get("over") or []
    view = over[-1] if over else None
    return view if isinstance(view, Board) else None


def open_board(screen, cwd: str | None = None):
    """Show the board, read fresh."""
    b = current(screen) or Board(screen, cwd)
    b.refresh(force=True)
    if b not in screen.slots["over"]:
        screen.slots["over"].append(b)
    screen.invalidate()
    return b


def tick(screen, force: bool = False) -> None:
    """The agent watcher's pass, while this tree works: read again if a second
    has gone by, or now if `force`."""
    b = current(screen)
    if b is not None:
        b.refresh(force=force)


@dataclass
class _Inside:
    """An entry stepped into: its rows once read, and where it is scrolled to
    (None until first drawn: it opens at the newest)."""

    entry: agentboard.Entry
    lines: list | None = None
    off: int | None = None
    wrapped: tuple | None = None


class Board:
    # Read by `Screen._over_view`: a view in `over` that takes the arrows,
    # Enter and Escape.
    takes_keys = True

    def __init__(self, screen, cwd: str | None = None):
        self.screen = screen
        self.reader = agentboard.Reader(cwd or os.getcwd())
        self.entries: list[agentboard.Entry] = []
        self.sel: str | None = None
        self._sel_at = 0
        self._list_off = 0
        self.inside: _Inside | None = None
        self._read_at = 0.0
        self._reading = threading.Lock()
        self.window = Window(_Control(self), always_hide_cursor=True)

    def __pt_container__(self):
        return self.window

    # -- data ------------------------------------------------------------

    def refresh(self, force: bool = False) -> bool:
        """Read again if due."""
        now = _now()
        if not force and now - self._read_at < REFRESH_S:
            return False
        if not self._reading.acquire(blocking=False):
            return False  # a read is already under way
        try:
            self._read_at = now
            try:
                rows = self.reader.read()
            except Exception:  # noqa: BLE001
                return False
        finally:
            self._reading.release()
        keys = [e.key for e in rows]
        sel = self.sel
        if sel not in keys:
            sel = keys[min(self._sel_at, len(keys) - 1)] if keys else None
        self.entries, self.sel = rows, sel
        self.screen.invalidate()
        return True

    def selected(self) -> agentboard.Entry | None:
        for e in self.entries:
            if e.key == self.sel:
                return e
        return self.entries[0] if self.entries else None

    # -- keys ------------------------------------------------------------

    def move(self, n: int) -> None:
        if self.inside is not None:
            if self.inside.lines is None:
                return  # not landed yet: it opens at the newest
            self.inside.off = max(0, (self.inside.off or 0) + n)
        elif self.entries:
            keys = [e.key for e in self.entries]
            i = keys.index(self.sel) if self.sel in keys else 0
            i = max(0, min(len(keys) - 1, i + n))
            self.sel, self._sel_at = keys[i], i
        self.screen.invalidate()

    def enter(self) -> None:
        """Step into the selected one."""
        e = self.selected()
        if e is None or self.inside is not None:
            return
        inside = self.inside = _Inside(e)

        def load():
            try:
                if e.kind == "terminal":
                    lines = agentboard.peer_rows(e)
                else:
                    lines = agentboard.conversation(e)
            except Exception as err:  # noqa: BLE001
                lines = [("head", agentboard.clean(f"could not read: {err}"))]
            inside.lines = lines
            self.screen.invalidate()

        threading.Thread(target=load, name="board-in", daemon=True).start()
        self.screen.invalidate()

    def escape(self) -> None:
        """Out of a conversation, then off the screen."""
        if self.inside is not None:
            self.inside = None
        else:
            self.close()
        self.screen.invalidate()

    def close(self) -> None:
        over = self.screen.slots["over"]
        while self in over:
            over.remove(self)

    # -- drawing ---------------------------------------------------------

    def render(self, width: int, height: int) -> list[list]:
        """Exactly `height` rows of at most `width` cells each."""
        width, height = max(1, width), max(1, height)
        body = max(0, height - 2)
        if self.inside is not None:
            label, extra, rows = self._inside_rows(width, body)
        else:
            label, extra = "agents", self._count_words()
            rows = self._board_rows(width, body)
        top = caps.rule(caps.CAPS[0], label, "━", caps.CAPS[1], width, extra)
        bottom = caps.rule(caps.CAPS[2], "", "━", caps.CAPS[3], width)
        rows = (rows + [[]] * body)[:body]
        out = [[("class:rule", top)]] + rows + [[("class:rule", bottom)]]
        return out[:height]

    def _count_words(self) -> str:
        n = len(self.entries)
        needs = sum(e.group == "needs" for e in self.entries)
        words = f"this folder · {n}"
        return f"{words} · {needs} needs you" if needs else words

    def _board_rows(self, width: int, body: int) -> list[list]:
        if not self.entries:
            return [
                [],
                _text(
                    "  no agents in this session's tree, and no other "
                    "terminal in this folder",
                    self._style("muted"),
                    width,
                ),
            ]
        if width >= TWO_PANES:
            left = int(width * LIST_SHARE)
            right = width - left - 2
            lrows = self._list_rows(left, body)
            rrows = self._detail_rows(right, body)
            out = []
            for i in range(body):
                lr = lrows[i] if i < len(lrows) else []
                rr = rrows[i] if i < len(rrows) else []
                out.append(
                    _pad(lr, left) + [("class:rule", "│"), ("", " ")] + rr
                )
            return out
        detail = self._detail_rows(width, body)
        listed = self._list_rows(width, body)
        # The list first, and the brief in what is left
        want = min(len(listed), max(4, body - min(len(detail) + 1, 7)))
        listed = self._list_rows(width, want)
        room = body - len(listed) - 1
        if room < 2:
            return listed[:body]
        e = self.selected()
        name = e.name if e is not None else ""
        rule = caps.rule("─", name, "─", "─", width)
        return listed + [[("class:rule", rule)]] + detail[:room]

    # -- the list --------------------------------------------------------

    def _list_rows(self, width: int, rows: int, air: bool = True):
        """Group headings and rows, windowed so the selection shows."""
        lines: list[list] = []
        at = 0
        group = None
        name_w = min(
            14, max((_cells(e.name) for e in self.entries), default=4)
        )
        for e in self.entries:
            if e.group != group:
                group = e.group
                if lines and air:
                    lines.append([])
                n = sum(x.group == group for x in self.entries)
                lines.append(
                    [
                        ("", " "),
                        (
                            self._style(group, bold=True),
                            agentboard.TITLES[group],
                        ),
                        (self._style("muted"), f"  {n}"),
                    ]
                )
            if e.key == self.sel or (self.sel is None and not at):
                at = len(lines)
            lines.append(self._entry_row(e, width, name_w))
        if rows <= 0:
            return []
        if air and len(lines) > rows:
            return self._list_rows(width, rows, air=False)
        # Keep the selection in view, moving the window as little as
        # can be.
        off = min(self._list_off, max(0, len(lines) - rows))
        if at < off:
            off = at
        elif at >= off + rows:
            off = at - rows + 1
        if off and at == off and lines[off - 1]:
            off -= 1  # show the heading over the first row of a group
        self._list_off = off
        return [_crop(r, width) for r in lines[off : off + rows]]

    def _entry_row(self, e, width: int, name_w: int) -> list:
        here = e.key == self.sel
        bg = f" bg:{self.screen.theme.completion_current_bg}" if here else ""
        seq = "term " if e.kind == "terminal" else f"Seq {e.seq}"
        age = _age(e)
        fixed = 5 + name_w + 1 + 7 + 8
        show_seq = width - fixed >= 8
        doing_w = width - fixed + (0 if show_seq else 7)
        name_role = "user" if e.group != "done" else "text"
        if e.color and e.group != "done":
            # Its type's `color`, as one of the skin's fitted code
            # roles. The state is the mark's.
            name_role = _COLOR_ROLE.get(e.color, name_role)
        name_style = self._style(name_role, bold=e.group == "needs")
        row = [
            ("" + bg, " "),
            (self._style("accent") + bg, "▸" if here else " "),
            ("" + bg, " "),
            (self._style(_mark_role(e)) + bg, e.mark),
            ("" + bg, " "),
            (name_style + bg, _padto(e.name, name_w)),
            ("" + bg, " "),
        ]
        if show_seq:
            row += [(self._style("muted") + bg, _padto(seq, 5) + "  ")]
        row += [
            (
                self._style("text") + bg,
                _padto(_ell(e.doing, doing_w - 1), doing_w),
            ),
            (self._style("muted") + bg, _padto(age, 7, right=True) + " "),
        ]
        return row

    # -- the right pane --------------------------------------------------

    def _detail_rows(self, width: int, rows: int) -> list[list]:
        e = self.selected()
        if e is None or width < 8:
            return []
        m, tx = self._style("muted"), self._style("text")
        if e.kind == "terminal":
            what = "terminal · this folder"
        else:
            what = f"Seq {e.seq} · {e.under}"
            if e.reads_only:
                what += " · reads only"
        head = [
            [
                ("", " "),
                (self._style("user", bold=True), e.name),
                (m, "  " + what),
            ],
            [],
        ]
        if e.asks:
            head += _labelled("asks", e.asks, width, self._style("warn"), tx)
        for label, text in e.brief:
            head += _labelled(label, text, width, m, tx)
        if e.kind == "terminal":
            for label, text in e.facts:
                if label in ("since", "state", "last edit"):
                    head += _labelled(label, text, width, m, tx)
            head += [[]]
            head += _wrapped("  " + agentboard.reach(e), width, m, indent=2)
            return [_crop(r, width) for r in head][:rows]
        state = f"{_STATE_MARKS.get(e.state, e.mark)} {e.state}"
        if e.ncalls:
            state += f" · {e.ncalls} call{'s' * (e.ncalls != 1)}"
        if a := _age(e):
            state += f" · {a}"
        if e.files:
            state += f" · {len(e.files)} written"
        head += _labelled("state", state, width, m, tx)
        head += [
            [],
            [
                (
                    "class:rule",
                    " " + caps.rule("─", "live", "─", "─", width - 2),
                )
            ],
        ]
        calls = [self._call_row(c, e, width) for c in e.calls] or [
            [(m, " ┆ no calls yet")]
        ]
        # The newest calls are the ones that matter: cut from the
        # front.
        room = max(0, rows - len(head))
        rows_out = head + (calls[-room:] if room else [])
        return [_crop(r, width) for r in rows_out][:rows]

    def _call_row(self, c, e, width: int) -> list:
        m = self._style("muted")
        if c.ok is None and e.live:
            mark, role, tail = "◍", "warn", "running"
        elif c.ok is False:
            mark, role, tail = "✗", "error", c.elapsed
        else:
            mark, role, tail = "⧫", "accent", c.elapsed
        tool = _padto(_ell(c.tool, 8), 8)
        room = max(0, width - 5 - 8 - 1 - _cells(tail) - 1)
        return [
            (m, " ┆ "),
            (self._style(role), mark + " "),
            (self._style(role), tool),
            (self._style("text"), _padto(_ell(c.head, room), room)),
            (m, " " + tail),
        ]

    # -- a conversation --------------------------------------------------

    def _inside_rows(self, width: int, body: int):
        inside = self.inside
        e = inside.entry
        label = f"agents · {e.name}"
        m = self._style("muted")
        if inside.lines is None:
            return label, "", [[], [(m, "  reading…")]]
        if inside.wrapped is None or inside.wrapped[0] != width:
            rows: list[list] = []
            foot = [[]]
            for kind, text in inside.lines:
                if kind == "reach":
                    foot += _wrapped("  " + text, width, m, indent=2)
                else:
                    rows += self._said(kind, text, width)
            inside.wrapped = (width, rows, foot)
        _w, rows, foot = inside.wrapped
        foot = foot[: max(0, body - 1)]
        room = max(0, body - len(foot))
        top = max(0, len(rows) - room)
        if inside.off is None or inside.off > top:
            inside.off = top
        shown = rows[inside.off : inside.off + room]
        pos = ""
        if len(rows) > room and room:
            pos = f"{inside.off + 1}–{inside.off + len(shown)} of {len(rows)}"
        return label, pos, shown + [[]] * (room - len(shown)) + foot

    def _said(self, kind: str, text: str, width: int) -> list[list]:
        m, tx = self._style("muted"), self._style("text")
        if kind == "head":
            return [
                [],
                [
                    (
                        "class:rule",
                        " " + caps.rule("─", text, "─", "─", width - 2),
                    )
                ],
            ]
        if kind == "in":
            return _wrapped(
                text, width, tx, lead=(self._style("accent"), " » ")
            )
        if kind == "call":
            return [
                _crop(
                    [(m, " ┆ "), (self._style("accent"), "⧫ "), (tx, text)],
                    width,
                )
            ]
        if kind == "result":
            return [_crop([(m, " ┆ ⤷ "), (m, text)], width)]
        if kind == "fact":
            label, _, value = text.partition("  ")
            return _labelled(label, value, width, m, tx)
        return _wrapped(text, width, tx, lead=("", "   "))

    def _style(self, role: str, bold: bool = False) -> str:
        """A style off the live theme's roles."""
        t = self.screen.theme
        colour = {
            "needs": t.warn,
            "working": t.accent,
            "waiting": t.label,
            "done": t.muted,
        }.get(role) or getattr(t, role, t.text)
        return f"fg:{colour}" + (" bold" if bold else "")


class _Control(UIControl):
    """The board's rows, built at the size prompt_toolkit hands over."""

    def __init__(self, board: Board):
        self.board = board

    def create_content(self, width: int, height: int | None) -> UIContent:
        lines = self.board.render(width, height or 1)
        return UIContent(
            get_line=lambda i: lines[i] if i < len(lines) else [],
            line_count=len(lines),
            show_cursor=False,
        )

    def is_focusable(self) -> bool:
        return False

    def mouse_handler(self, mouse_event):
        if mouse_event.event_type == MouseEventType.SCROLL_UP:
            self.board.move(-1)
            return None
        if mouse_event.event_type == MouseEventType.SCROLL_DOWN:
            self.board.move(1)
            return None
        return NotImplemented


def _cells(text: str) -> int:
    from yvsai.ui.screen import _vlen

    return _vlen(text)


def _ell(text: str, cells: int) -> str:
    from yvsai.ui.screen import _fit

    text = str(text or "")
    if cells <= 0:
        return ""
    if _cells(text) <= cells:
        return text
    return _fit(text, cells - 1) + "…"


def _padto(text: str, cells: int, right: bool = False) -> str:
    from yvsai.ui.screen import _fit

    text = _fit(str(text or ""), max(0, cells))
    gap = " " * max(0, cells - _cells(text))
    return gap + text if right else text + gap


def _crop(row: list, width: int) -> list:
    """A row of fragments cut to `width` cells, whole glyphs only."""
    from yvsai.ui.screen import _fit

    out, used = [], 0
    for style, text in row:
        room = width - used
        if room <= 0:
            break
        piece = _fit(text, room)
        if piece:
            out.append((style, piece))
            used += _cells(piece)
    return out


def _pad(row: list, width: int) -> list:
    row = _crop(row, width)
    used = sum(_cells(t) for _s, t in row)
    return row + [("", " " * max(0, width - used))]


def _text(text: str, style: str, width: int) -> list:
    return _crop([(style, text)], width)


def _wrap(text: str, width: int) -> list[str]:
    """Words into lines of at most `width` cells; a word longer than a line is
    cut into pieces of one."""
    from yvsai.ui.screen import _chunks

    width = max(1, width)
    out: list[str] = []
    for para in str(text or "").split("\n"):
        line = ""
        for word in para.split(" "):
            for piece in (
                _chunks(word, width) if _cells(word) > width else [word]
            ):
                trial = f"{line} {piece}" if line else piece
                if _cells(trial) <= width:
                    line = trial
                else:
                    out.append(line)
                    line = piece
        out.append(line)
    return out


def _wrapped(text, width, style, indent: int = 0, lead=None) -> list[list]:
    """Wrapped rows; with `lead`, the first row opens with it and the rest hang
    under the text."""
    pre_style, pre = lead if lead else ("", " " * indent)
    hang = " " * _cells(pre)
    lines = _wrap(text, max(1, width - _cells(pre)))
    return [
        _crop([(pre_style, pre if i == 0 else hang), (style, ln)], width)
        for i, ln in enumerate(lines)
    ]


def _labelled(label, text, width, lstyle, tstyle) -> list[list]:
    """`label text`, the text hanging under itself."""
    pre = f" {label:<6} "
    lines = _wrap(text, max(1, width - _cells(pre)))
    hang = " " * _cells(pre)
    return [
        _crop([(lstyle, pre if i == 0 else hang), (tstyle, ln)], width)
        for i, ln in enumerate(lines)
    ]


# A state's own mark on the brief's state line, whatever its group: an agent
# asking for approval is still a working one.
_STATE_MARKS = {
    "new": agentboard.WORKING,
    "starting": agentboard.WORKING,
    "working": agentboard.WORKING,
    "idle": agentboard.WORKING,
    "blocked": agentboard.WORKING,
    "waiting": agentboard.WAITING,
    "finished": agentboard.DONE,
    "failed": agentboard.FAILED,
    "died": agentboard.FAILED,
    "killed": agentboard.FAILED,
}


def _age(e) -> str:
    from yvsai.core import roster

    a = roster.ago(e.since) if e.since else ""
    return f"{a} ago" if a and e.ago else a


_COLOR_ROLE = {
    "red": "error",
    "orange": "syn_num",
    "yellow": "syn_type",
    "green": "syn_str",
    "cyan": "accent",
    "blue": "primary",
    "purple": "syn_kw",
    "pink": "syn_fn",
}


def _mark_role(e) -> str:
    if e.group == "needs":
        return "warn"
    if e.group == "working":
        return "warn"
    if e.group == "waiting":
        return "accent"
    return (
        "error"
        if e.mark == agentboard.FAILED
        else ("ok" if e.mark == agentboard.DONE else "muted")
    )
