"""Full-screen layout: scrollable transcript on top, docked composer below."""

from __future__ import annotations

import bisect

import os
import re
import threading
import time as _time
import time
from dataclasses import dataclass, field
from collections.abc import Callable
from itertools import groupby
from operator import itemgetter

from prompt_toolkit.application import Application
from prompt_toolkit.completion import Completer, ThreadedCompleter
from prompt_toolkit.cursor_shapes import CursorShape
from prompt_toolkit.application.current import get_app
from prompt_toolkit.data_structures import Point
from prompt_toolkit.document import Document
from prompt_toolkit.filters import Condition, to_filter
from prompt_toolkit.formatted_text import (
    ANSI,
    FormattedText,
    to_formatted_text,
)
from prompt_toolkit.history import FileHistory
from prompt_toolkit.key_binding import KeyBindings, merge_key_bindings
from prompt_toolkit.layout import HSplit, Layout, VSplit, Window
from prompt_toolkit.layout.containers import (
    ConditionalContainer,
    DynamicContainer,
    Float,
    FloatContainer,
    ScrollOffsets,
)
from prompt_toolkit.buffer import Buffer
from prompt_toolkit.formatted_text.utils import split_lines
from prompt_toolkit.layout.controls import (
    BufferControl,
    FormattedTextControl,
    UIContent,
)
from prompt_toolkit.keys import Keys
from prompt_toolkit.layout.processors import (
    AfterInput,
    BeforeInput,
    ConditionalProcessor,
    PasswordProcessor,
    Processor,
    Transformation,
)
from prompt_toolkit.layout.utils import explode_text_fragments
from prompt_toolkit.mouse_events import MouseButton, MouseEvent, MouseEventType
from prompt_toolkit.layout.dimension import Dimension as D
from prompt_toolkit.layout.menus import CompletionsMenu
from prompt_toolkit.styles import BaseStyle, Style
from prompt_toolkit.styles.base import DEFAULT_ATTRS
from prompt_toolkit.utils import get_cwidth as cell_len
from prompt_toolkit.widgets import TextArea

from yvsai.core import trace
from yvsai.core.todo import _MARK
from yvsai.ui import (
    clipboard as _clipboard,
    colours,
    keymap,
    links as _links,
    motion,
    opener as _opener,
    pastes,
    selection as _selection,
    rewind_pick,
    roles,
    shellpane,
)
from yvsai.ui.dialog import Dialog
from yvsai.ui.find import Find
from yvsai.ui.palette import MAX_ROWS, Item, Palette
from yvsai.ui.slider import HEAT as _HEAT
from yvsai.ui.theme import Theme, prompt_toolkit_style


_ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")


class _CountedStyle(BaseStyle):
    def __init__(self) -> None:
        self._style = Style([])
        self._count = 0

    def set(self, style: Style) -> _CountedStyle:
        # The style first and the count after
        self._style = style
        self._count += 1
        return self

    def bump(self) -> None:
        self._count += 1

    def get_attrs_for_style_str(self, style_str, default=DEFAULT_ATTRS):
        return self._style.get_attrs_for_style_str(style_str, default)

    @property
    def style_rules(self):
        return self._style.style_rules

    def invalidation_hash(self):
        return ("screen-style", id(self), self._count)


_FRAGS_KEPT = frozenset({"picture"})

PASTE_WAIT = 1.0
# Seconds within which a second click on the same target is the second half of
# a double click, and opens nothing more (`_click_open`).
OPEN_AGAIN = 0.6


def _clipboard_contents() -> tuple[str, object]:
    """What ^V finds: `("image", bytes)`, `("text", str)`, `("none", None)` or
    `("large", bytes)` past `clipboard.PASTE_MAX`."""
    from yvsai.core import imaging

    data = imaging.clipboard_image()
    if data:
        return "image", data
    try:
        text = _clipboard.read()
    except _clipboard.TooLarge as e:
        return "large", e.args[0] if e.args else None
    return ("text", text) if text else ("none", None)


def _parse(text: str) -> list[tuple[str, str]]:
    """ANSI text to fragments."""
    return [
        (style, "".join(f[1] for f in group))
        for style, group in groupby(
            to_formatted_text(ANSI(text)), key=itemgetter(0)
        )
    ]


def _ends_default(text: str, was_default: bool) -> bool:
    """Is the ANSI state back to default at the end of this row?"""
    hits = _ANSI_RE.findall(text)
    if not hits:
        return was_default
    return hits[-1] in ("\x1b[0m", "\x1b[m")


# How long a turn has to run before the spinner is worth showing.
SPINNER_DELAY = 0.2

# Cells of rule between the left cap and the eye on the busy rule
_EYE_INSET = 4

# How long a lone Escape waits before prompt_toolkit gives up on it being the
# start of an arrow key and delivers it.
ESCAPE_FLUSH = 0.05

# How long the second Escape has to arrive.
DOUBLE_ESC = 0.6

# Below this the composer, the transcript and the status line are competing for
# rows that do not exist
MIN_COLS = 60


class _Cancelled:
    """What `ask_secret` returns when the user pressed Escape."""

    def __bool__(self) -> bool:
        return False

    def __repr__(self) -> str:
        return "CANCELLED"


CANCELLED = _Cancelled()

MIN_ROWS = 14

# What the rest of the screen needs while the ? overlay is up: the composer,
# its two rules, the status line and a couple of rows of transcript.
HELP_CHROME = 6


@dataclass
class Block:
    """A foldable region of the transcript."""

    kind: str  # "reasoning", "call", "result", "output"
    lines: list[str]
    summary: str = ""
    collapsed: bool = True
    # Set when a user opens this one themselves, so auto-collapse leaves it
    # alone afterwards.
    reopened: bool = False
    anchor: int = 0  # index in Transcript.lines where it sits
    source: list | None = None
    # Body row index -> a file this program will open on a plain click.
    targets: dict[int, str] = field(default_factory=dict)
    # (the text, its rows parsed) for a kind in `_FRAGS_KEPT`, so a frame
    # that draws it again unchanged is a lookup rather than a parse.
    frags: tuple | None = field(default=None, repr=False, compare=False)
    owed: bool = field(default=False, repr=False, compare=False)
    # The step this block is one of the rows of (`ui/steps.py`), or None
    # for a block on the buffer itself.
    parent: object = field(default=None, repr=False, compare=False)
    # A Write's or an Update's short body. A fold drops both, and the block
    # then opens on `lines`, the whole fold, as every other block does.
    brief: object = field(default=None, repr=False, compare=False)
    short: list = field(default_factory=list, repr=False, compare=False)

    def shown(self) -> list[str]:
        """The rows under the head while the block is open."""
        return self.short if self.brief is not None else self.lines

    def render(self) -> str:
        """The block as it belongs on screen, in the state it is in."""
        if self.collapsed:
            return self.header()
        body = "\n".join(self.shown())
        if self.kind in ("result", "paste"):
            return body
        return self.header() + "\n" + body

    def header(self) -> str:
        """The summary line, phrased for the state it is actually in."""
        if self.collapsed:
            return self.summary
        out = self.summary
        if self.kind == "step":
            return out.replace(" ⋯", " ⌄")
        # Only the marker now.
        for a, b in (("hidden ⋯", "shown"), ("hidden", "shown"), (" ⋯", "")):
            if a in out:
                return out.replace(a, b)
        return out


@dataclass(frozen=True)
class Checkpoint:
    """Where the buffer was, precisely enough to come back to it."""

    lines: int
    col: int
    blocks: frozenset
    cuts: int


# `Transcript._dirty_to` for a change that may have moved every row after it: a
# write, a trim, a fold.
_ALL = 1 << 62


class _Chunk:
    __slots__ = ("a", "b", "text", "nrows", "parsed")

    def __init__(self, a: int, b: int, text: str, nrows: int) -> None:
        self.a, self.b, self.text, self.nrows = a, b, text, nrows
        self.parsed = None


DROP = "\x00drop"


def _span(row) -> int:
    """How many lines a source owns past its first: a `Flow`'s span, and none
    for a row."""
    return getattr(row, "span", 0) or 0


def live_rows(lines: list[str]) -> list[str]:
    """The rows `lines` draw as text: a dropped line is none, and a line a
    drawing joined several rows onto is each of them."""
    return [r for ln in lines if ln != DROP for r in ln.split("\n")]


class Transcript:
    """Append-only line buffer holding pre-rendered ANSI."""

    # The parsed-fragment cache is keyed to the dirty flag, so it is
    # invalidated in exactly one place rather than at every mutation site
    @property
    def _dirty(self) -> bool:
        return self.__dirty

    @_dirty.setter
    def _dirty(self, value: bool) -> None:
        self.__dirty = value
        if value:
            self._ft_cache = None
            self._rows_cache = None

    TAIL = 400
    # Lines a baked chunk holds, about: what a frame parses to draw one row
    # of it.
    CHUNK = 64

    TRIM = 2000

    def __init__(self, max_lines: int = 20000):
        self.__dirty = False
        self._ft_cache = None  # parsed fragments, see formatted()
        self._rows_cache = None  # the same, split per row
        self.lines: list[str] = []
        self.max_lines = max_lines
        self._lock = threading.Lock()
        # The body renderer and width of the last resize, for a block
        # it passed folded and that is opened later.
        self._rewrap = None
        self.on_write = None  # set by Screen
        self.rendered_lines = 1
        self.blocks: dict[int, Block] = {}
        self.sources: dict[int, object] = {}
        self._pfx_n = 0
        self._pfx_rows = 0
        self._pfx_chunks: list[_Chunk] = []
        # The chunks that draw a row, and the row each starts on: what
        # a frame's `get_line` bisects (`rows`).
        self._pfx_live: list[_Chunk] = []
        self._pfx_starts: list[int] = []
        self._tail_text = ""
        self._tail_rows = 0
        # The tail text `rows` last parsed, and what it parsed to.
        self._tail_seen: str | None = None
        self._tail_parsed: list = []
        self._tail_list: list[str] = []
        self._tail_kept: list = []
        # The lowest buffer index whose rendered row may have changed.
        # Every mutation says where it happened, so the prefix above it
        # survives.
        self._dirty_from = 0
        self._dirty_to = _ALL
        self._dirty = True
        self._last_notify = 0.0
        self._notify_interval = 0.05  # 20 fps ceiling
        # Bumped by anything that moves existing rows out from under an
        # absolute index
        self._cuts = 0
        # Bumped by every mutation, in `_touch`: the find bar asks it
        # whether the hits it holds still describe the buffer.
        self.version = 0

    @property
    def cuts(self) -> int:
        """How many times rows moved out from under an absolute index."""
        return self._cuts

    def _touch(self, idx: int = 0, to: int | None = None) -> None:
        """Mark the buffer changed from `idx` downwards."""
        if idx < self._dirty_from:
            self._dirty_from = idx
        end = _ALL if to is None else to
        if self._dirty_to == _ALL or end == _ALL:
            self._dirty_to = _ALL
        else:
            self._dirty_to = max(self._dirty_to, end)
        self._dirty = True
        self.version += 1

    def _notify(self, force: bool = False) -> None:
        if self.on_write is None:
            return
        now = time.monotonic()
        if force or (now - self._last_notify) >= self._notify_interval:
            self._last_notify = now
            try:
                self.on_write()
            except Exception:  # noqa: BLE001
                pass

    def write(self, text: str) -> None:
        if not text:
            return
        with self._lock:
            # Keep a trailing partial line open so streamed chunks
            # concatenate.
            first = len(self.lines) - 1 if self.lines else 0
            parts = text.split("\n")
            if self.lines:
                self.lines[-1] += parts[0]
                parts = parts[1:]
            self.lines.extend(parts)
            self._touch(first)
            if len(self.lines) > self.max_lines:
                # With headroom. Trimming back to exactly the
                # cap means a trim on the next write too, and
                # on every write after it.
                room = max(1, min(self.TRIM, self.max_lines // 10))
                cut = len(self.lines) - self.max_lines + room
                del self.lines[:cut]
                self._shift_anchors(cut)
                self._cuts += 1
                self._touch(0)
        # Deliberately NOT forced per newline.
        self._notify()

    def _shift_anchors(self, cut: int) -> None:
        """Move the blocks down with the lines, and drop what fell off."""
        if not self.blocks and not self.sources:
            return
        moved: dict[int, Block] = {}
        for anchor, b in self.blocks.items():
            a = anchor - cut
            if a < 0:
                continue  # its line is gone; so is it
            b.anchor = a
            moved[a] = b
        self.blocks = moved
        # Sources move with the anchors and for the same reason: both
        # are absolute indices into `lines`.
        self.sources = {
            i - cut: r for i, r in self.sources.items() if i - cut >= 0
        }

    def clear(self) -> None:
        with self._lock:
            self.lines = []
            self.blocks = {}
            # A source pointing into an emptied buffer would redraw
            # onto the first rows of the next conversation.
            self.sources = {}
            self._cuts += 1
            self._drop_prefix()
            self._touch(0)

    def checkpoint(self) -> Checkpoint:
        """Where the buffer is now."""
        with self._lock:
            return Checkpoint(
                lines=len(self.lines),
                col=len(self.lines[-1]) if self.lines else 0,
                blocks=frozenset(self.blocks),
                cuts=self._cuts,
            )

    def rewind(self, m: Checkpoint) -> bool:
        """Take back everything written since `m`."""
        with self._lock:
            if m.cuts != self._cuts:
                return False
            del self.lines[m.lines :]
            if self.lines and len(self.lines) == m.lines:
                self.lines[-1] = self.lines[-1][: m.col]
            self.blocks = {
                a: b for a, b in self.blocks.items() if a in m.blocks
            }
            # Everything at or past the cut is gone
            self.sources = {
                i: r
                for i, r in self.sources.items()
                if (i + n <= m.lines - 1 if (n := _span(r)) else i < m.lines)
            }
            self._drop_prefix()
            self._touch(0)
        self._notify(force=True)
        return True

    def add_block(
        self,
        kind: str,
        lines: list[str],
        summary: str,
        source: list[str] | None = None,
        targets: dict[int, str] | None = None,
        at: int | None = None,
    ) -> Block:
        with self._lock:
            held = (
                at is not None
                and 0 <= at < len(self.lines) - 1
                and self.lines[at] == ""
                and at not in self.blocks
            )
            # Reuse the open trailing line as the placeholder.
            if held:
                anchor = at
            elif self.lines and self.lines[-1] == "":
                anchor = len(self.lines) - 1
            else:
                anchor = len(self.lines)
                self.lines.append("")
            b = Block(
                kind=kind,
                lines=lines,
                summary=summary,
                anchor=anchor,
                source=source,
                targets=dict(targets or {}),
            )
            self.blocks[anchor] = b
            # Leave an open trailing line, as write() does.
            if anchor == len(self.lines) - 1:
                self.lines.append("")
            self._touch(anchor, anchor + 1 if held else None)
        self._notify(force=True)
        return b

    def fold_from(
        self,
        start: int,
        kind: str,
        summary: str,
        lines: list[str] | None = None,
        targets: dict[int, str] | None = None,
        source: list | None = None,
    ) -> Block | None:
        """Turn everything written since `start` into a folded block."""
        with self._lock:
            if start >= len(self.lines):
                return None
            captured = live_rows(self.lines[start:])
            del self.lines[start:]
            self.sources = {
                i: r for i, r in self.sources.items() if i + _span(r) <= start
            }
            self.blocks = {a: b for a, b in self.blocks.items() if a < start}
            self._touch(start)
            b = Block(
                kind=kind,
                lines=captured if lines is None else list(lines),
                summary=summary,
                anchor=len(self.lines),
                source=source,
                targets=dict(targets or {}),
            )
            self.blocks[b.anchor] = b
            self.lines.append("")
            # Leave an OPEN line after the anchor, as write() does.
            self.lines.append("")
        self._notify(force=True)
        return b

    def fold_range(
        self,
        start: int,
        end: int,
        kind: str,
        summary: str,
        lines: list[str] | None = None,
    ) -> Block | None:
        with self._lock:
            if not (0 <= start < end <= len(self.lines)):
                return None
            if any(start <= a < end for a in self.blocks):
                return None
            captured = live_rows(self.lines[start:end])
            self.lines[start] = ""
            for i in range(start + 1, end):
                self.lines[i] = "\x00drop"
            self.sources = {
                i: r
                for i, r in self.sources.items()
                if not (i < end and i + max(1, _span(r)) > start)
            }
            b = Block(
                kind=kind,
                lines=captured if lines is None else list(lines),
                summary=summary,
                anchor=start,
            )
            self.blocks[start] = b
            self._touch(start)
        self._notify(force=True)
        return b

    def remember(self, idx: int, row) -> None:
        """Record what the line at `idx` was drawn from."""
        with self._lock:
            self.sources[idx] = row

    def remember_flow(self, idx: int, flow, cuts: int) -> bool:
        """False, recording nothing, when a trim moved the lines since the
        drawing began (`cuts`)."""
        with self._lock:
            end = len(self.lines) - 1
            if cuts != self._cuts or not 0 <= idx < end:
                return False
            flow.span = end - idx
            for i in range(idx + 1, end):
                self.sources.pop(i, None)
            self.sources[idx] = flow
            return True

    def put_flow(self, idx: int, flow, rows: list[str]) -> None:
        """Lay `rows` over the lines `flow` owns, if it still owns them."""
        with self._lock:
            if self.sources.get(idx) is not flow:
                return
            changed = self._lay(idx, flow.span, rows)
        if changed:
            self._notify(force=True)

    def _lay(self, idx: int, span: int, rows: list[str]) -> bool:
        """Lay a drawing's rows over its `span` lines, moving no index."""
        if idx + span > len(self.lines):
            return False
        changed = False
        last = span - 1
        for k in range(span):
            if k < last:
                new = rows[k] if k < len(rows) else DROP
            else:
                new = "\n".join(rows[k:]) if k < len(rows) else DROP
            if self.lines[idx + k] != new:
                self.lines[idx + k] = new
                changed = True
        if changed:
            self._touch(idx, idx + span)
        return changed

    def rebake(
        self,
        cols: int,
        render_row,
        wrap_body=None,
        lo: int = 0,
        hi: int | None = None,
    ) -> int:
        changed = 0
        with self._lock:
            top = len(self.lines) if hi is None else hi
            for idx, row in list(self.sources.items()):
                if not (0 <= idx < len(self.lines)):
                    continue
                if idx >= top or idx + max(1, _span(row)) <= lo:
                    continue
                line = render_row(row, cols)
                if _span(row):
                    changed += self._lay(idx, row.span, line)
                    continue
                hit = False
                if self.lines[idx] != line:
                    self.lines[idx] = line
                    hit = True
                blk = self.blocks.get(idx)
                if blk is not None and blk.summary != line:
                    blk.summary = line
                    hit = True
                if hit:
                    self._touch(idx, idx + 1)
                    changed += 1
            for anchor, b in list(self.blocks.items()):
                if b.brief is None or b.collapsed:
                    continue
                if not (lo <= anchor < top):
                    continue
                short = render_row(b.brief, cols)
                if isinstance(short, str):
                    short = short.split("\n")
                b.owed = True
                if b.short != short:
                    b.short = list(short)
                    self._touch(anchor, anchor + 1)
                    changed += 1
            if wrap_body is not None:
                self._rewrap = (wrap_body, cols)
                for anchor, b in list(self.blocks.items()):
                    if not b.source:
                        continue
                    if b.brief is not None and not b.collapsed:
                        b.owed = True
                        continue
                    if b.collapsed:
                        # Folded, it draws its summary
                        # alone: its body is drawn
                        # again when it is opened.
                        b.owed = True
                        continue
                    body = wrap_body(b.source, cols, b.kind)
                    if b.lines != body:
                        b.lines = body
                        self._touch(anchor, anchor + 1)
                        changed += 1
        if changed:
            self._notify(force=True)
        return changed

    def take_from(self, start: int) -> list[tuple[str, object, Block | None]]:
        out: list[tuple[str, object, Block | None]] = []
        with self._lock:
            if not (0 <= start < len(self.lines)):
                return out
            for i in range(start, len(self.lines)):
                blk = self.blocks.pop(i, None)
                src = self.sources.pop(i, None)
                line = self.lines[i]
                if blk is None and line in ("", DROP):
                    continue
                out.append((line, src, blk))
            del self.lines[start:]
            self.sources = {
                i: r for i, r in self.sources.items() if i + _span(r) <= start
            }
            self.lines.append("")
            self._touch(start)
        self._notify(force=True)
        return out

    def refresh(self, block: Block) -> None:
        """Draw `block`'s own row again: its summary or body changed in place
        (a step's live head ticking, a child opened)."""
        with self._lock:
            if self.blocks.get(block.anchor) is not block:
                return
            self._touch(block.anchor, block.anchor + 1)
        self._notify(force=True)

    def forget(self, idx: int) -> None:
        """Drop a remembered row: the line at `idx` no longer draws it."""
        with self._lock:
            self.sources.pop(idx, None)

    def replace_line(self, idx: int, text: str) -> bool:
        """Repaint one already-written line."""
        with self._lock:
            if not (0 <= idx < len(self.lines)):
                return False
            if self.lines[idx] == text:
                return True
            self.lines[idx] = text
            self._touch(idx, idx + 1)
        self._notify(force=True)
        return True

    def mark(self) -> int:
        """Index where the next line written will land."""
        with self._lock:
            if self.lines and self.lines[-1] == "":
                return len(self.lines) - 1
            return len(self.lines)

    def redraw_block(self, block: Block, lines: list[str], still) -> bool:
        with self._lock:
            if self.blocks.get(block.anchor) is not block or not still():
                return False
            if block.lines is not lines:
                block.lines = lines
                # In place: the body of the one line it is
                # anchored at.
                self._touch(block.anchor, block.anchor + 1)
        self._notify(force=True)
        return True

    def _freshen(self, block: Block) -> None:
        """Draw a block a resize passed folded at the width it now has."""
        if not block.owed or self._rewrap is None:
            return
        wrap_body, cols = self._rewrap
        with self._lock:
            block.lines = wrap_body(block.source, cols, block.kind)
            block.owed = False

    def open_brief(self, block: Block, brief, rows: list[str]) -> None:
        """Open `block` on its short body: a Write's or an Update's first rows
        (`render.brief_rows`), drawn again at a resize from `brief`."""
        with self._lock:
            if self.blocks.get(block.anchor) is not block:
                return
            block.brief = brief
            block.short = list(rows)
            block.collapsed = False
            self._touch(block.anchor, block.anchor + 1)
        self._notify(force=True)

    def _fold_brief(self, block: Block) -> None:
        """A short body folded: from here it is a block like any other, and
        opens on the whole fold."""
        block.brief = None
        block.short = []
        block.collapsed = True

    def toggle(self, block: Block) -> None:
        if block.brief is not None and not block.collapsed:
            # A click on an edit shown short folds it; the next
            # opens the whole diff.
            self._fold_brief(block)
        else:
            block.collapsed = not block.collapsed
        if not block.collapsed:
            block.reopened = True
        parent = block.parent
        if parent is not None:
            # A row of a step: the step draws it, at its own inner
            # width.
            toggled = getattr(parent.source, "toggled", None)
            with self._lock:
                if toggled is not None:
                    toggled(block)
                self._touch(parent.anchor, parent.anchor + 1)
            self._notify(force=True)
            return
        if not block.collapsed:
            self._freshen(block)
        self._touch(block.anchor, block.anchor + 1)
        self._notify(force=True)

    def collapse_all(self, kind: str) -> None:
        """Close every block of this kind the user has not opened."""
        low = len(self.lines)
        # A dict keyed by anchor, not a list
        for b in reversed(list(self.blocks.values())):
            # A short body is open by design, not by accident: an
            # edit shows what it changed until somebody folds it.
            if b.kind != kind or b.reopened or b.brief is not None:
                continue
            if not b.collapsed:
                low = min(low, b.anchor)
            b.collapsed = True
        self._touch(low)
        self._notify(force=True)

    def toggle_folds(self, kind="reasoning") -> bool:
        """Close everything of this kind that is open, or open the newest."""
        kinds = (kind,) if isinstance(kind, str) else tuple(kind)
        mine = [b for b in self.blocks.values() if b.kind in kinds]
        if not mine:
            return False
        low = len(self.lines)
        if open_ones := [b for b in mine if not b.collapsed]:
            for b in open_ones:
                if b.brief is not None:
                    self._fold_brief(b)
                b.collapsed = True
                low = min(low, b.anchor)
        else:
            newest = mine[-1]
            newest.collapsed = False
            self._freshen(newest)
            # Opened by hand, so automation leaves it alone
            # afterwards
            newest.reopened = True
            low = newest.anchor
        self._touch(low)
        self._notify(force=True)
        return True

    def block_at_line(self, line: int) -> Block | None:
        """The block whose HEADER occupies composed row `line`, if any."""
        if line < 0:
            return None
        with self._lock:
            row = 0
            for i in range(len(self.lines)):
                blk = self.blocks.get(i)
                text = blk.render() if blk is not None else self.lines[i]
                if text == "\x00drop":
                    continue
                n = text.count("\n") + 1
                if row <= line < row + n:
                    if blk is None:
                        return None
                    head = blk.header().count("\n") + 1
                    if line < row + head:
                        return blk
                    # An open step: a click on one of its
                    # rows reaches the row's own fold.
                    child_at = getattr(blk.source, "child_at", None)
                    if blk.kind == "step" and child_at is not None:
                        return child_at(line - row - head)
                    return None
                row += n
        return None

    def target_at_line(self, line: int) -> str | None:
        """The file a plain click on composed row `line` should open."""
        if line < 0:
            return None
        with self._lock:
            row = 0
            for i in range(len(self.lines)):
                blk = self.blocks.get(i)
                text = blk.render() if blk is not None else self.lines[i]
                if text == "\x00drop":
                    continue
                n = text.count("\n") + 1
                if row <= line < row + n:
                    if blk is None or blk.collapsed or not blk.targets:
                        return None
                    # `render()` puts the header above the
                    # body for every kind but `result`,
                    # which drops it
                    head = (
                        0
                        if blk.kind == "result"
                        else blk.header().count("\n") + 1
                    )
                    return blk.targets.get(line - row - head)
                row += n
        return None

    def sources_between(self, a: int, b: int) -> dict[int, object]:
        """The remembered row (`sources`) on each composed row from `a` to `b`,
        both included, for the rows that have one: what a copy asks to know a
        code row from prose."""
        out: dict[int, object] = {}
        with self._lock:
            if not self.sources:
                return out
            row = 0
            for i in range(len(self.lines)):
                if row > b:
                    break
                blk = self.blocks.get(i)
                text = blk.render() if blk is not None else self.lines[i]
                if text == "\x00drop":
                    continue
                n = text.count("\n") + 1
                if blk is None and a <= row <= b and i in self.sources:
                    out[row] = self.sources[i]
                row += n
        return out

    def line_at_row(self, row: int) -> tuple[int, int]:
        """The buffer line composed row `row` is drawn from, and how many rows
        into that line it sits."""
        with self._lock:
            at = 0
            for i in range(len(self.lines)):
                blk = self.blocks.get(i)
                text = blk.render() if blk is not None else self.lines[i]
                if text == DROP:
                    continue
                n = text.count("\n") + 1
                if at + n > row:
                    return i, row - at
                at += n
            return max(0, len(self.lines) - 1), 0

    def row_of_line(self, idx: int, off: int = 0) -> int:
        """The composed row line `idx` starts on, plus `off` rows into it where
        it still has that many: `line_at_row` the other way."""
        with self._lock:
            at = 0
            for i in range(min(idx, len(self.lines))):
                blk = self.blocks.get(i)
                text = blk.render() if blk is not None else self.lines[i]
                if text != DROP:
                    at += text.count("\n") + 1
            if 0 <= idx < len(self.lines):
                blk = self.blocks.get(idx)
                text = blk.render() if blk is not None else self.lines[idx]
                if text != DROP:
                    at += min(off, text.count("\n"))
            return at

    def _rows(self, a: int, b: int, keep: list | None = None) -> list[str]:
        out = []
        for i in range(a, b):
            blk = self.blocks.get(i)
            row = blk.render() if blk is not None else self.lines[i]
            if row != "\x00drop":
                if keep is not None and blk is not None:
                    if blk.kind in _FRAGS_KEPT:
                        keep.append((len(out), blk))
                out.append(row)
        return out

    def _drop_prefix(self) -> None:
        self._cut_prefix(0)

    def _cut_prefix(self, idx: int) -> None:
        """Keep the baked chunks that end at or above line `idx` and drop the
        rest, to be baked again from there."""
        keep = 0
        while keep < len(self._pfx_chunks) and self._pfx_chunks[keep].b <= idx:
            keep += 1
        del self._pfx_chunks[keep:]
        self._pfx_n = self._pfx_chunks[-1].b if self._pfx_chunks else 0
        self._index_chunks()

    def _mend_prefix(self, lo: int, hi: int) -> None:
        chunks = self._pfx_chunks
        if hi == _ALL or hi > self._pfx_n:
            self._cut_prefix(lo)
            return
        k0 = 0
        while k0 < len(chunks) and chunks[k0].b <= lo:
            k0 += 1
        k1 = k0
        while k1 < len(chunks) and chunks[k1].a < hi:
            k1 += 1
        if k0 == len(chunks):
            return
        start = chunks[k0].a
        end = chunks[k1].a if k1 < len(chunks) else self._pfx_n
        mid, reached = self._chunks_of(start, end)
        if reached != end:
            self._cut_prefix(lo)
            return
        chunks[k0:k1] = mid
        self._index_chunks()

    def _index_chunks(self) -> None:
        """The chunks that draw a row and the row each starts on."""
        self._pfx_live, self._pfx_starts, at = [], [], 0
        for c in self._pfx_chunks:
            if c.nrows:
                self._pfx_live.append(c)
                self._pfx_starts.append(at)
                at += c.nrows
        self._pfx_rows = at

    def _bake(self, target: int) -> None:
        """Fold buffer lines up to `target` into the kept prefix, as chunks of
        about `CHUNK` lines, each parsed only when a frame first asks for one
        of its rows (`rows`)."""
        made, reached = self._chunks_of(self._pfx_n, target)
        self._pfx_chunks.extend(made)
        self._pfx_n = reached
        self._index_chunks()

    def _chunks_of(self, start: int, end: int) -> tuple[list, int]:
        made: list = []
        rows: list[str] = []
        at, default = start, True
        for i in range(start, end):
            blk = self.blocks.get(i)
            row = blk.render() if blk is not None else self.lines[i]
            if row != DROP:
                rows.append(row)
            default = _ends_default(row, default)
            if default and (i + 1 - at >= self.CHUNK or i + 1 == end):
                text = "\n".join(rows)
                n = text.count("\n") + 1 if rows else 0
                made.append(_Chunk(at, i + 1, text, n))
                rows, at = [], i + 1
        return made, at

    def _chunk_rows(self, c: _Chunk) -> list:
        """Held to the count baking read off the text, so a frame's row count
        and what it can index are one number however the parser reads an odd
        sequence."""
        got = c.parsed
        if got is None:
            got = list(split_lines(_parse(c.text)))
            if len(got) < c.nrows:
                got += [[] for _ in range(c.nrows - len(got))]
            del got[c.nrows :]
            c.parsed = got
        return got

    def _rebuild(self) -> None:
        """Bring the row count and the tail up to date, cheaply."""
        if not self._dirty:
            return
        if self._dirty_from < self._pfx_n:
            self._mend_prefix(self._dirty_from, self._dirty_to)
        # Everything but the tail, whatever changed
        target = max(0, len(self.lines) - self.TAIL)
        if target > self._pfx_n:
            self._bake(target)
        kept: list = []
        rows = self._rows(self._pfx_n, len(self.lines), kept)
        self._tail_list, self._tail_kept = rows, kept
        self._tail_text = "\n".join(rows)
        self._tail_rows = self._tail_text.count("\n") + 1 if rows else 0
        self.rendered_lines = max(1, self._pfx_rows + self._tail_rows)
        self._dirty = False
        self._dirty_from = len(self.lines)
        self._dirty_to = 0

    def _compose(self) -> str:
        """The whole buffer as one string, blocks spliced in at their anchors."""
        self._rebuild()
        parts = [c.text for c in self._pfx_live]
        if self._tail_rows:
            parts.append(self._tail_text)
        return "\n".join(parts)

    def line_count(self) -> int:
        with self._lock:
            self._rebuild()
            return self.rendered_lines

    def rows(self) -> tuple[Callable[[int], list], int]:
        """The rendered rows, as one fragment list each, for the control."""
        with self._lock:
            if self._rows_cache is not None and not self._dirty:
                return self._rows_cache
            self._rebuild()
            tail = []
            if self._tail_rows:
                if self._tail_text != self._tail_seen:
                    self._tail_parsed = self._tail_lines()
                    self._tail_seen = self._tail_text
                tail = self._tail_parsed
            live, starts = list(self._pfx_live), list(self._pfx_starts)
            top, rows_of = self._pfx_rows, self._chunk_rows

            def get_line(i: int) -> list:
                if 0 <= i < top:
                    k = bisect.bisect_right(starts, i) - 1
                    return rows_of(live[k])[i - starts[k]]
                j = i - top
                return tail[j] if 0 <= j < len(tail) else []

            self._rows_cache = (get_line, max(1, top + len(tail)))
            return self._rows_cache

    def _tail_lines(self) -> list:
        """The tail parsed into rows, a kept block's rows from its cache."""
        rows, kept = self._tail_list, self._tail_kept
        if not kept:
            return list(split_lines(_parse(self._tail_text)))
        out: list = []
        start, start_default = 0, True

        def parse(a: int, b: int) -> None:
            if b > a:
                out.extend(split_lines(_parse("\n".join(rows[a:b]))))

        for at, blk in kept:
            before = (
                _ends_default("\n".join(rows[start:at]), start_default)
                if at > start
                else start_default
            )
            if not before:
                continue
            parse(start, at)
            row = rows[at]
            got = blk.frags
            if got is None or got[0] != row:
                got = (row, list(split_lines(_parse(row))))
                blk.frags = got
            out.extend(got[1])
            start, start_default = at + 1, _ends_default(row, True)
        parse(start, len(rows))
        return out

    def formatted(self) -> FormattedText:
        """Render to fragments, and record how many lines that produced."""
        with self._lock:
            if self._ft_cache is not None and not self._dirty:
                return self._ft_cache
            self._rebuild()
            ft: list = []
            for c in self._pfx_live:
                for row in self._chunk_rows(c):
                    if ft:
                        ft.append(("", "\n"))
                    ft.extend(row)
            if self._tail_rows:
                if self._pfx_rows:
                    ft.append(("", "\n"))
                ft.extend(_parse(self._tail_text))
            self._ft_cache = ft
            return ft


class _ScrollControl(FormattedTextControl):
    """FormattedTextControl that routes wheel events to the owning Screen."""

    def __init__(self, screen: Screen, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._screen = screen

    def mouse_handler(self, mouse_event: MouseEvent):
        r = self._screen._on_mouse(mouse_event)
        if r is NotImplemented:
            return super().mouse_handler(mouse_event)
        return r

    def preferred_width(self, max_available_width: int) -> int | None:
        """No preference: the transcript takes the room it is given."""
        return None

    def create_content(self, width: int, height: int | None):
        """Build content from the transcript's own rows, cursor clamped."""
        get_line, count = self._screen.transcript.rows()
        # The find bar's marks, on the rows drawn and no others.
        get_line = self._screen.find.lines(get_line)
        self._screen._selection_live()
        get_line = self._screen.selection.lines(get_line)
        get_line = _with_a_cell(get_line)
        cur = self.get_cursor_position() if self.get_cursor_position else None
        if cur is None:
            cur = Point(x=0, y=0)
        if cur.y > count - 1:
            cur = Point(x=0, y=max(0, count - 1))
        # FormattedTextControl.mouse_handler reads this when we hand a
        # click back to it.
        self._fragments = []
        return UIContent(
            get_line=get_line,
            line_count=count,
            show_cursor=self.show_cursor,
            cursor_position=cur,
        )


def _with_a_cell(get_line):
    def get(i: int) -> list:
        frags = get_line(i)
        for f in frags:
            if f[1] and "ZeroWidthEscape" not in f[0]:
                return frags
        return [*frags, ("", " ")]

    return get


def fit_row(text: str, hint: str, pad: int, room: int) -> tuple[str, str]:
    """One palette row's two columns, cropped to fit beside each other."""
    if len(text) > pad - 2:
        text = text[: max(0, pad - 3)].rstrip() + "…"
    if len(hint) > room:
        hint = hint[: max(0, room - 1)].rstrip() + "…"
    return text, hint


def _vlen(text: str) -> int:
    """Cells, not codepoints."""
    from yvsai.ui.render import visible_len

    return visible_len(str(text))


def _fit(text: str, cells: int) -> str:
    """`text` cropped to at most `cells` cells, whole glyphs only."""
    from yvsai.ui.render import visible_len

    text = str(text)
    if cells <= 0:
        return ""
    if visible_len(text) <= cells:
        return text
    out = []
    used = 0
    for ch in text:
        w = visible_len(ch)
        if used + w > cells:
            break
        out.append(ch)
        used += w
    return "".join(out)


def _chunks(text: str, cells: int) -> list[str]:
    """`text` cut into pieces of at most `cells` cells each."""
    text = str(text)
    if not text:
        return [""]
    out = []
    rest = text
    while rest:
        piece = _fit(rest, max(1, cells))
        if not piece:  # a single glyph wider than the room
            piece = rest[0]
        out.append(piece)
        rest = rest[len(piece) :]
    return out


def _soft_chunks(text: str, cells: int) -> list[str]:
    """`text` in pieces of at most `cells` cells that join back to it byte for
    byte, each ending after its last space, unless what follows that space is
    too wide for a row of its own; then where it is wide."""
    text = str(text)
    if not text:
        return [""]
    out: list[str] = []
    rest = text
    head = 4 * max(1, cells) + 8
    while rest:
        if len(rest) <= head and _vlen(rest) <= cells:
            out.append(rest)
            break
        piece = _fit(rest[:head], max(1, cells)) or rest[0]
        k = piece.rfind(" ")
        if 0 <= k < len(piece) - 1:
            # The word the space starts, read no further than a row
            # could hold: a report's card is sixty thousand
            # characters.
            end = rest.find(" ", k + 1, k + 2 + 2 * cells)
            if end >= 0 and _vlen(rest[k + 1 : end]) <= cells:
                piece = piece[: k + 1]
            elif end < 0 and _vlen(rest[k + 1 : k + 2 + 2 * cells]) <= cells:
                piece = piece[: k + 1]
        out.append(piece)
        rest = rest[len(piece) :]
    return out


def _ell(text: str, cells: int) -> str:
    text = str(text)
    if _vlen(text) <= cells:
        return text
    return _fit(text, cells - 1) + "…" if cells > 1 else _fit(text, cells)


def _flat(text) -> str:
    """Text from outside as one printable line: a newline or an escape in it
    would break the card's frame (`dialog.one_line`)."""
    from yvsai.ui.dialog import one_line

    return one_line(text)


def _capital(text: str) -> str:
    """The first letter raised, unless raising it changes its length."""
    head = text[:1].upper()
    return head + text[1:] if len(head) == 1 else text


# A word a phrase starts with: lowercase letters and an apostrophe. A label
# whose first word is `rm`, `/home` or `--force` is not one.
_PHRASE_HEAD = re.compile(r"[a-z][a-z'’]*")
# What a name holds and a phrase does not.
_NAME_MARKS = frozenset("/@\\`=$<>|{}[]_~")


def _said(label) -> str:
    """A question card's label as the kit draws one: a phrase with a capital,
    "not now" → "Not now", and a name as written."""
    text = _flat(label)
    words = text.split()
    if (
        len(words) > 1
        and _PHRASE_HEAD.fullmatch(words[0])
        and not any(w.startswith("-") or _NAME_MARKS & set(w) for w in words)
    ):
        return _capital(text)
    return text


def _described(text) -> str:
    """An option's description as a sentence: the kit's rows read with a
    capital, and "named in its settings" under a capitalised label read as a
    fragment."""
    text = _flat(text)
    words = text.split()
    if len(words) > 1 and _PHRASE_HEAD.fullmatch(words[0]):
        return _capital(text)
    return text


def _crop_frags(frags, cells: int) -> list[tuple[str, str]]:
    """Fragments cropped to `cells` in all, the last one cut with `…`."""
    out: list[tuple[str, str]] = []
    used = 0
    for style, text in frags:
        w = _vlen(text)
        if used + w <= cells:
            out.append((style, text))
            used += w
            continue
        if cells - used > 0:
            out.append((style, _ell(text, cells - used)))
        break
    return out


def _parse_mouse(data: str):
    """A terminal's mouse report as (button, kind, modifiers, x, y), the cell
    0-based on the screen, read the way prompt_toolkit reads the three
    encodings it knows: X10's bytes, urxvt's and xterm's SGR."""
    from prompt_toolkit.key_binding.bindings.mouse import (
        UNKNOWN_BUTTON,
        UNKNOWN_MODIFIER,
        typical_mouse_events,
        urxvt_mouse_events,
        xterm_sgr_mouse_events,
    )

    try:
        if data[2] == "M":
            code, x, y = map(ord, data[3:])
            button, kind, mods = typical_mouse_events[code]
            # Surrogate escapes, as prompt_toolkit undoes them.
            if x >= 0xDC00:
                x -= 0xDC00
            if y >= 0xDC00:
                y -= 0xDC00
            x, y = x - 32, y - 32
        else:
            body = data[2:]
            sgr = body[:1] == "<"
            if sgr:
                body = body[1:]
            code, x, y = map(int, body[:-1].split(";"))
            if sgr:
                button, kind, mods = xterm_sgr_mouse_events[code, body[-1]]
            else:
                button, kind, mods = urxvt_mouse_events.get(
                    code,
                    (
                        UNKNOWN_BUTTON,
                        MouseEventType.MOUSE_MOVE,
                        UNKNOWN_MODIFIER,
                    ),
                )
    except (IndexError, KeyError, TypeError, ValueError):
        return None
    if kind is None:
        return None
    return button, kind, mods, x - 1, y - 1


def shell_mark(text: str) -> str:
    """`!!`, `!` or nothing: the shell mode a composer line is in."""
    if text.startswith("!!"):
        return "!!"
    return "!" if text.startswith("!") else ""


class _HideMark(Processor):
    """Draws a shell line without its mark, which the prompt shows."""

    def apply_transformation(self, ti) -> Transformation:
        k = len(shell_mark(ti.document.text)) if ti.lineno == 0 else 0
        if not k:
            return Transformation(ti.fragments)
        rest = list(explode_text_fragments(ti.fragments))
        dropped = 0
        while rest and dropped < k:
            if "[ZeroWidthEscape]" not in rest[0][0]:
                dropped += 1
            rest = rest[1:]
        return Transformation(
            rest,
            source_to_display=lambda i: max(0, i - k),
            display_to_source=lambda i: i + k,
        )


def _render_hold_release() -> None:
    """Let the live tool row count again once an approval card closes."""
    from yvsai.ui import render as _render

    _render.hold_live("")


class Screen:
    """Owns the terminal."""

    # How long the window must stay one size before the feed is drawn again
    # at it (`_reflow_soon`).
    REFLOW_SETTLE = 0.15
    # Lines a slice of a resize's leftover draws
    REFLOW_SLICE = 400

    def __init__(
        self,
        theme: Theme,
        history_file: str,
        transcript: Transcript,
        completer: Completer | None = None,
        status: Callable[[], FormattedText] | None = None,
        on_submit: Callable[[str], None] | None = None,
        on_interrupt: Callable[[], None] | None = None,
        on_background: Callable[[], None] | None = None,
        on_link: Callable[[str, bool], None] | None = None,
        palette_items: Callable[[], list] | None = None,
        jobs_items: Callable[[], list] | None = None,
        plan: Callable[[], object] | None = None,
        goal: Callable[[], object] | None = None,
        on_image: Callable[[bytes], int] | None = None,
        queued: Callable[[], list] | None = None,
        on_unqueue: Callable[[], str] | None = None,
        slate: Callable[[], str] | None = None,
        slate_mode: Callable[[], tuple[str, str]] | None = None,
        slate_cost: Callable[[], str] | None = None,
        ground: str = "auto",
        setting=None,
    ):
        from yvsai.ui import caps as _caps

        _caps.probe()
        # The screen draws in roles (`ui/roles.py`)
        self.roles = roles.RoleColours(theme)
        self.setting = setting or (lambda name, default: default)
        self._card_shown_at: float | None = None
        self.theme = roles.sentinel_theme(theme)
        self._ground = ground
        self._style = _CountedStyle()
        self.transcript = transcript
        self.status = status or (lambda: [])
        self.on_submit = on_submit
        self.on_interrupt = on_interrupt
        self.on_background = on_background
        self.on_link = on_link
        # An opener that refused a click's target, from its own thread:
        # a toast in the opener's words (`ui/opener.py`).
        self.on_open_failed = self._open_failed
        self._press: tuple[int, int, bool] | None = None
        # Where the report being dispatched landed on the screen, for
        # that one dispatch (`_landed`).
        self._raw: tuple[int, int] | None = None
        self._sel_cuts = 0
        # What a click last opened, and when (`_click_open`).
        self._last_open: tuple[str, float] | None = None
        # Shift+Tab.
        self.on_mode_cycle = None
        self._esc_at = 0.0
        # Command palette. Deliberately NOT a modal that owns the
        # keyboard. See ui/palette.py. The ? overlay.
        self._help = False
        self._aside: dict | None = None
        # What background work to name on the opening rule, or "" for
        # none.
        self._palette = Palette()
        self._palette_items = palette_items or (lambda: [])
        # Rows for the jobs panel, as (id, text). Screen does not know
        # what a job is, the same way it does not know what a command
        # is.
        self._jobs_items = jobs_items or (lambda: [])
        # What the slate's closing rule says: the model and the
        # approval mode.
        self.slate = slate or (lambda: "")
        # The mode, drawn as its own coloured fragment on the closing
        # rule.
        self.slate_mode = slate_mode or (lambda: ("", "class:rule"))
        self.slate_cost = slate_cost or (lambda: "")
        self._palette_rows: list[Item] = []
        # The model's own plan, pinned above the composer. A callable
        # rather than the list itself, because /new replaces it.
        self._plan = plan or (lambda: None)
        self._plan_open = False
        # What the project is working towards, above the plan. A
        # callable for the same reason: it is replaced, not mutated.
        self._goal = goal or (lambda: None)
        self.on_image = on_image
        self.queued = queued
        self.on_unqueue = on_unqueue
        self._clip_told = False
        self.busy = False
        # Push-to-talk (`ui/voicebar.py`): None until the terminal
        # hands one over, so a screen built anywhere else types spaces.
        self.voice = None
        self._follow = True  # auto-scroll unless the user scrolled up
        # The settle timer of a resize (`_reflow_soon`), and how many
        # times the feed has been drawn again
        self._reflow_at = None
        self.reflows = 0
        # What a resize left at the old width: (width, trim count, lo,
        # hi)
        self._owed = None

        # secret modal state, same shape as the approval one below: the
        # worker thread parks on an event while the UI collects the
        # answer.
        self._secret: dict | None = None
        self._secret_value: str | None = None
        self._secret_event = threading.Event()
        self._secret_buf = Buffer(multiline=False)
        self._secret_control = BufferControl(
            buffer=self._secret_buf,
            input_processors=[PasswordProcessor("•")],
        )

        # question modal state.
        self._ask = None  # a core.ask.Question, or None
        self._ask_index = 0
        # Which tab. len(questions) is the review, which is why this is
        # an index rather than a reference to a Question.
        self._ask_at = 0
        # The tabs you are not on.
        self._ask_saved: list[dict] = []
        self._ask_picked: set[int] = set()
        self._ask_event = threading.Event()
        self._ask_lock = threading.Lock()
        self._ask_answer: tuple[list[str], str] = ([], "")
        self._ask_buf = Buffer(multiline=False)
        # The empty write-in says what typing does, the kit's field
        # rule: a note, the answer in place of the list, or the answer
        # itself.
        self._ask_control = BufferControl(
            buffer=self._ask_buf,
            input_processors=[
                ConditionalProcessor(
                    AfterInput(
                        lambda: self._ask_placeholder(),
                        style="class:picker.desc",
                    ),
                    Condition(lambda: bool(self._ask_placeholder())),
                )
            ],
        )

        # approval modal state. The worker thread parks on
        # `_appr_event` while the UI thread collects a choice, so the
        # model never sees a half-answered prompt.
        self._appr: dict | None = None
        self._appr_choice: str = "deny"
        self._appr_index: int = 3  # default = deny; fail closed
        self._appr_off: int = 0  # scroll offset into the command
        self._appr_event = threading.Event()
        # One modal, so one asker at a time. See ask_approval.
        self._appr_lock = threading.Lock()
        self.APPR_CHOICES = (
            "once",
            "session",
            "always",
            "always_tool",
            "deny",
        )
        # The letter for each answer, in the card's order. One table,
        # read by the bindings and by the card, so what is drawn is
        # what is bound.
        self.APPR_KEYS = (
            ("o", "once"),
            ("s", "session"),
            ("a", "always"),
            ("e", "always_tool"),
            ("d", "deny"),
        )
        self.APPR_LABELS = {
            "once": "once",
            "session": "this session",
            "always": "always, this target",
            "always_tool": "always, every call",
            "deny": "deny",
        }

        self._last_key = 0.0
        self._last_cols = 0
        self.side = None
        self.toasts = None
        self._spin_elapsed = -1.0
        self._spin_tokens = 0
        self._spin_i = 0
        self._spin_word = ""
        self._spin_dir = "up"

        self.input = TextArea(
            height=D(min=1, max=6),
            prompt=self._prompt_fragments,
            style="class:composer",
            multiline=True,
            wrap_lines=True,
            history=FileHistory(history_file),
            completer=ThreadedCompleter(completer) if completer else None,
            complete_while_typing=True,
        )
        self.input.window.dont_extend_height = to_filter(True)

        # The cursor may not stand inside a marker.
        def _no_cursor_inside_a_marker(buf) -> None:
            from yvsai.core import imaging

            if self._snapping:
                return  # our own correction, arriving back here
            want = imaging.snap_cursor(
                buf.text, buf.cursor_position, self._cursor_was
            )
            self._cursor_was = want
            if want != buf.cursor_position:
                self._snapping = True
                try:
                    buf.cursor_position = want
                finally:
                    self._snapping = False

        self._snapping = False
        self._cursor_was = 0
        self.input.buffer.on_cursor_position_changed += (
            _no_cursor_inside_a_marker
        )

        # Shell mode (`shell_mark`): the line keeps its `!`, drawn as
        # the prompt and taken off the text, and the cursor never
        # stands in front of it.
        procs = self.input.control.input_processors
        at = next(
            (i for i, p in enumerate(procs) if isinstance(p, BeforeInput)),
            len(procs),
        )
        procs.insert(at, _HideMark())
        procs.append(
            ConditionalProcessor(
                AfterInput(
                    lambda: self._voice_live(), style="class:status.sep"
                ),
                Condition(lambda: bool(self._voice_live())),
            )
        )

        # Before the mark is a place nothing draws
        def _cursor_after_the_mark(buf) -> None:
            k = len(shell_mark(buf.text))
            if buf.cursor_position < k:
                buf.cursor_position = k

        self.input.buffer.on_cursor_position_changed += _cursor_after_the_mark
        self.input.buffer.on_text_changed += _cursor_after_the_mark

        # A line set whole that holds a paste of this process shows its
        # token again, never the paste spread across the composer
        # (`ui/pastes.py`).
        def _paste_as_token(buf) -> None:
            if len(buf.text) <= pastes.BIG_CHARS and "\n" not in buf.text:
                return
            short = pastes.collapse(buf.text)
            if short != buf.text:
                buf.document = Document(short, len(short))

        self.input.buffer.on_text_changed += _paste_as_token

        self.body = Window(
            content=_ScrollControl(
                self,
                self.transcript.formatted,
                focusable=False,
                show_cursor=False,
                get_cursor_position=self._tail_point,
            ),
            wrap_lines=True,
            always_hide_cursor=True,
            scroll_offsets=ScrollOffsets(bottom=0),
            # weight=1 with no max: HSplit gives every spare row to
            # the transcript.
            height=D(min=1, weight=1000),
        )

        # Where the surfaces built after the themes go so each fills a
        # slot and none of them rewrites `_layout`
        self.slots: dict[str, list] = {
            "side": [],
            "under": [],
            "bar": [],
            "over": [],
        }
        self.floats: list[Float] = []
        # ^F's bar, in the `bar` slot while it is up (`ui/find.py`),
        # and the rows Esc Esc's rewind picker lists, which the Repl
        # installs
        self.find = Find(self)
        # A drag over the transcript (`ui/selection.py`) and where its
        # text goes: the clipboard, both ways (`ui/clipboard.py`).
        self.selection = _selection.Selection()
        self.clip_write = self._clip_write
        self.rewind_rows = None
        # A command's dialog, in the same slot while it is up: a bare
        # `/set` and the switches open one, and it holds the keyboard
        # (`ui/dialog.py`).
        self.dialog = Dialog(self)
        # The user's own shell, drawn in `under` while `/shell` has it
        # open (`ui/shellpane.py`).
        self.shell_pane = shellpane.Pane(self)

        # Every edit to the composer, so tick() knows when to stay out
        # of the way. `on_text_changed` rather than a catch-all key
        # binding.
        self.input.buffer.on_text_changed += lambda _b: self.note_keystroke()
        self.input.buffer.on_text_changed += lambda _b: (
            self.side.blur() if self.side is not None else None
        )

        self.transcript.on_write = self.invalidate

        # Under the ASCII fallback every mark is translated on the way
        # out, at prompt_toolkit's output so no fragment builder has to
        # know.
        from prompt_toolkit.application.current import get_app_session

        from yvsai.ui import caps as _caps

        self.app = Application(
            layout=Layout(self._layout(), focused_element=self.input),
            # The whole table is off while the shell holds the
            # keyboard
            key_bindings=merge_key_bindings(
                [
                    shellpane.bindings(self.shell_pane, self._keys()),
                    self._mouse_keys(),
                ]
            ),
            style=self._style.set(Style.from_dict(self._styles())),
            style_transformation=self.roles,
            full_screen=True,
            # Inside the mark door, so the fallback and a skin's
            # icon map still translate what it lets through
            output=_caps.mark_output(_links.guard(get_app_session().output)),
            # A STEADY block, not the terminal's blinking default.
            cursor=CursorShape.BLOCK,
            # In the alternate screen the terminal has no
            # scrollback of its own, and most terminals translate
            # the wheel into arrow keys
            mouse_support=True,
            refresh_interval=0,
            # The same answer rich is given. Left to their own
            # detection the two can disagree on one terminal.
            color_depth=colours.detect().ptk,
        )
        self.app.ttimeoutlen = ESCAPE_FLUSH

    # -- styling ----------------------------------------------------------

    def _styles(self) -> dict[str, str]:
        t = self.theme
        d = prompt_toolkit_style(t)
        d.update(
            {
                "composer": "",
                "rule": t.border,
                "status": t.muted,
                "status.val": t.primary,
                "status.good": t.status_good,
                "status.warn": t.status_warn,
                "status.bad": t.status_critical,
                "status.sep": t.border,
                # Words that explain, on a card or a dialog: an
                # option's description, a row's help.
                "card.note": t.muted,
                # A chosen word on a panel: the accent in bold,
                # so under NO_COLOR the bold still says which.
                # The effort slider's levels wear their heat
                # instead, below.
                "card.pick": f"{t.accent} bold",
                # The slider's heat ramp (`slider.heat`): each
                # level its role, cool to hot, and the
                # highlighted one and its ▲ in bold.
                **{f"heat.{r}": getattr(t, r) for r in _HEAT},
                **{f"heat.{r}.pick": f"{getattr(t, r)} bold" for r in _HEAT},
                # The permission mode on the closing rule.
                # Manual is the calm state (everything asks),
                # Yolo the loud one (the safety is off).
                "mode.manual": t.status_good,
                "mode.yolo": t.status_warn,
                # The composer's shell mode (`shell_mark`):
                # both rules, the `!` prompt and the words on
                # the closing rule.
                "shell.mode": t.accent,
                # The `!` itself, in bold: one thin glyph read
                # fainter than the rules round it in a real
                # terminal
                "shell.mark": f"{t.accent} bold",
                # The cards and panels are glass with a lighter
                # rim on a card's top edge and a shade along
                # its floor
                "appr": f"bg:{t.status_bg}",
                "appr.sel": f"bg:{t.primary} {t.status_bg} bold",
                "card.rim": t.rim,
                "card.shade": t.shade,
                "picker.title": f"{t.accent} bold",
                "picker.sub": t.muted,
                "picker.tab": t.muted,
                "picker.tab.on": f"bg:{t.primary} {t.status_bg} bold",
                "picker.ptr": f"{t.accent} bold",
                "picker.label": t.text,
                "picker.label.on": f"{t.accent} bold",
                "picker.value": t.primary,
                "picker.on": f"{t.ok} bold",
                "picker.desc": t.muted,
                "picker.group": f"{t.label} bold",
                "picker.meta": t.muted,
                "picker.meta.on": t.text,
                "picker.keys": f"{t.muted} italic",
                "picker.err": t.error,
                "picker.fact": f"{t.text} bold",
                "ground": f"{self.ground_style()} {self._weight()}".strip(),
            }
        )
        return d

    def _weight(self) -> str:
        """The root's weight: the terminal's bold face, or nothing."""
        return (
            "bold" if self.setting("text_weight", "regular") == "heavy" else ""
        )

    def ground_style(self) -> str:
        """The root's background: the theme's ground, or nothing."""
        if self._ground == "clear":
            return ""
        if colours.detect() not in (colours.Depth.TRUE, colours.Depth.C256):
            return ""
        # The text colour too: anything drawn with no colour of its own
        # would otherwise be the terminal's
        if self._ground == "auto" and self.theme.terminal_ground:
            return f"fg:{self.theme.text}"
        return f"bg:{self.theme.ground} fg:{self.theme.text}"

    def _now(self) -> float:
        """The clock motion is drawn against; one seam, so a test can hold it
        still."""
        return _time.monotonic()

    def _gradients(self) -> bool:
        """Whether a step of colour along a rule can be drawn as one."""
        return colours.detect() in (colours.Depth.TRUE, colours.Depth.C256)

    def _motion_on(self) -> bool:
        """`motion on`, on a terminal that can draw it."""
        try:
            on = str(self.setting("motion", "on")) == "on"
        except Exception:  # noqa: BLE001
            on = False
        return on and self._gradients()

    def _fill(self, n: int, moving: bool = False) -> list:
        """`n` cells of a chrome rule's fill: the still sheen, or the sweep
        while a call runs, in the live theme's real colours (a step between two
        roles is not a role, `ui/motion.py`)."""
        if n <= 0 or not self._gradients():
            return [("class:rule", "━" * max(0, n))]
        t = self.roles.real
        if moving and self._motion_on():
            return motion.sweep(n, self._now(), t.border, t.sheen)
        return list(motion.sheen(n, t.border, t.sheen))

    def _sheen_frags(self, frags: list, moving: bool = False) -> list:
        """Lay the fill over a rule's longest run of `━`, text untouched: the
        rule reads the same and is lit at its middle."""
        if not self._gradients():
            return frags
        import re

        best = None
        for i, (st, tx) in enumerate(frags):
            if st != "class:rule":
                continue
            for m in re.finditer("━{4,}", tx):
                if best is None or m.end() - m.start() > best[2] - best[1]:
                    best = (i, m.start(), m.end())
        if best is None:
            return frags
        i, a, b = best
        st, tx = frags[i]
        mid = self._fill(b - a, moving)
        head = [(st, tx[:a])] if a else []
        tail = [(st, tx[b:])] if b < len(tx) else []
        return frags[:i] + head + mid + tail + frags[i + 1 :]

    def _rim(self, n: int) -> list:
        """A card's top rule after its label: `n` cells of `─` and the corner,
        glinting once as the card appears and then at rest."""
        plain = [("class:card.rim", "─" * n + "┐")]
        since = self._card_shown_at
        if since is None or n <= 0 or not self._motion_on():
            return plain
        t = self.roles.real
        g = motion.glint(n, since, self._now(), t.rim, t.accent, fill="─")
        if g is None:
            return plain
        return g + [("class:card.rim", "┐")]

    def set_ground(self, mode: str) -> None:
        self._ground = mode
        self._style.set(Style.from_dict(self._styles()))
        self._restyle_on_loop()

    def restyle(self, theme: Theme) -> None:
        """Switch to `theme`, the real one."""
        self.roles.set(theme)
        self.theme = roles.sentinel_theme(theme)
        self._style.set(Style.from_dict(self._styles()))
        self._restyle_on_loop()

    def _restyle_on_loop(self) -> None:
        """Count the style once more from the renderer's own thread."""
        loop = getattr(self.app, "loop", None)
        if loop is None:
            self.invalidate()
            return

        def again() -> None:
            self._style.bump()
            self.invalidate()

        try:
            loop.call_soon_threadsafe(again)
        except RuntimeError:  # a closed loop: nothing draws any more
            pass

    # How long a keystroke owns the screen. The spinner ticks every 0.15s,
    # so this is a few frames.
    TYPING_GRACE = 0.4

    def note_keystroke(self) -> None:
        """A key landed."""
        self._last_key = _time.monotonic()

    def tick(
        self,
        elapsed: float,
        tokens: int,
        word: str = "",
        direction: str = "up",
    ) -> None:
        """Progress callback from the worker's spinner thread."""
        self._spin_elapsed = elapsed
        self._spin_tokens = tokens
        self._spin_word = word
        self._spin_dir = direction
        self._spin_i += 1
        if _time.monotonic() - self._last_key < self.TYPING_GRACE:
            return
        try:
            self.app.invalidate()
        except Exception:  # noqa: BLE001
            pass

    def _too_small(self) -> bool:
        return self.width() < MIN_COLS or self.height() < MIN_ROWS

    def _too_small_fragments(self):
        """Say the size, say the minimum, and stop."""
        w, h = self.width(), self.height()
        lines = [
            "window too small",
            f"{w}x{h} — needs {MIN_COLS}x{MIN_ROWS}",
            "resize, or /quit",
        ]
        out: list[tuple[str, str]] = []
        for i, ln in enumerate(lines):
            cls = "class:status.bad" if i == 0 else "class:status.sep"
            out += [(cls, f" {ln}"[: max(0, w)]), ("", "\n")]
        return out

    def _spinner_visible(self) -> bool:
        """Running, and running long enough to be worth saying so."""
        return self._spin_elapsed >= SPINNER_DELAY

    def spinner_fragments(self):
        """The live readout, now the LABEL of the opening rule."""
        if not self._spinner_visible():
            return []
        from yvsai.ui import caps

        cols = max(8, self.width())
        a, b = caps.CAPS[0], caps.CAPS[1]
        fill = "━"
        t = self.theme
        eye = t.eye  # steady; see Theme.eye for why it does not animate
        word = self._spin_word or "Working"
        secs = self._spin_elapsed
        from yvsai.core.clock import took

        when = took(secs, tenths=False)
        if secs > 20:
            when = f"⧗ {when}"
        arrow = "↓" if self._spin_dir == "down" else "↑"
        n = f" {self._spin_tokens:,}" if self._spin_tokens else ""
        toks = f"· {arrow}{n}"
        cls = "class:status.warn" if secs > 20 else "class:status.val"
        # Imported here, not at module scope: render pulls in caps,
        # which imports render back, and screen is on the far side of
        # that.
        from yvsai.ui import render as _render

        if (c := _render.compacting()) is not None:
            return self._veil_forming(c, eye, cls, when, cols)

        # What holds the last slot before the cap: the session's spend
        # where there is a price, and Esc where there is not.
        spend = self.slate_cost()
        tail = spend or "Esc"
        tail_cls = "class:status.val" if spend else "class:status.sep"
        # The rule reads ◤━━━━ ◉ Bash… · ↓ 641 ━━━━━━━━━━━ 18s ━ $0.043
        # ━◥ LEFT off the left cap, the eye inset a few cells
        lead = fill * _EYE_INSET
        rightcap = ("class:rule", f"{fill}{b}")
        clock_right = [
            ("class:status.val", f" {when} "),
            ("class:rule", fill),
            (tail_cls, f" {tail} "),
            rightcap,
        ]
        bare_right = [(tail_cls, f" {tail} "), rightcap]
        for body, right in (
            (f"{word}… {toks}", clock_right),
            (f"{word}… · {arrow}", clock_right),
            (f"{word}…", clock_right),
            (f"{word}…", bare_right),
            ("", bare_right),
        ):
            left = [
                ("class:rule", f"{a}{lead} "),
                (cls, f"{eye} "),
            ]
            if body and self._motion_on():
                # The word shimmers; the counts after it do
                # not, since a number that glows reads as a
                # number that changed.
                real = self.roles.real
                head = f"{word}…"
                left += motion.shimmer(
                    head, self._now(), real.muted, real.user
                )
                left.append(("class:status.val", f"{body[len(head) :]} "))
            elif body:
                left.append(("class:status.val", f"{body} "))
            frags = self._cap_frags(left, right, cols)
            if frags is not None:
                return self._sheen_frags(frags, moving=True)
        # Not even the eye and Esc fit
        return [("class:rule", caps.rule(a, "", fill, b, cols))]

    def _veil_forming(self, c, frame, cls, when, cols, now=None):
        """Compaction draws the veil arriving, not a generic bar."""
        from yvsai.ui import caps
        from yvsai.ui import render as _render
        from yvsai.ui.render import visible_len

        def vis(frags) -> int:
            return sum(visible_len(t) for _c, t in frags)

        a, b = caps.CAPS[0], caps.CAPS[1]
        fill = "━"
        solid, hatched = _render.compacting_progress(now)
        pct = f"{min(98, int(round((solid + hatched) * 100)))}%"
        calls = int(c.get("calls") or 0)
        stage = f" · part {c.get('call') or 1} of {calls}" if calls > 1 else ""
        lead = [
            ("class:rule", f"{a}{fill * _EYE_INSET} "),
            (cls, f"{frame} "),
        ]
        rightcap = ("class:rule", f"{fill}{b}")
        pct_frag = ("class:status.val", f" {pct} ")
        clock = ("class:status.val", f" {when} ")
        esc = ("class:status.sep", " Esc ")
        bar = ("class:rule", fill)
        rights = {
            "full": [pct_frag, bar, clock, bar, esc, rightcap],
            "no_clock": [pct_frag, bar, esc, rightcap],
            "pct": [pct_frag, rightcap],
            "bare": [rightcap],
        }
        for label, right in (
            (f"compacting{stage}", rights["full"]),
            ("compacting", rights["full"]),
            ("compacting", rights["no_clock"]),
            ("compacting", rights["pct"]),
            ("compacting", rights["bare"]),
        ):
            body = [
                ("class:status.val", f"{label} "),
                ("class:rule", f"{fill} "),
            ]
            if self._motion_on():
                # The word shimmers as the working word does;
                # the stage after it does not.
                real = self.roles.real
                body = motion.shimmer(
                    "compacting", self._now(), real.muted, real.user
                ) + [
                    ("class:status.val", f"{label[len('compacting') :]} "),
                    ("class:rule", f"{fill} "),
                ]
            room = cols - vis(lead) - vis(body) - vis(right)
            if room >= 4:
                rule = _render.fog_rule(room, solid, hatched, self._spin_i)
                return lead + body + [("class:status.sep", rule)] + right
        # Not even four cells of fog. The word and the cap, then the
        # word cropped like every other row.
        body = [("class:status.val", "compacting")]
        pad = cols - vis(lead) - vis(body) - vis([rightcap])
        if pad >= 0:
            return lead + body + [("class:rule", fill * pad), rightcap]
        text = _fit("".join(t for _c, t in lead + body), cols)
        return [("class:rule", text + fill * max(0, cols - visible_len(text)))]

    # The prompt while a turn runs. `⋯` and not `…`: they draw the same and
    # only one of them is Neutral width.
    BUSY_PROMPT = "⋯"

    COMPOSER_MAX = 6

    def _composer_rows(self) -> int:
        """How many rows what you have typed actually needs."""
        room = max(8, self.width() - 5)
        rows = 0
        for i, line in enumerate((self.input.buffer.text or "").split("\n")):
            used = cell_len(line) + (3 if i == 0 else 0)
            rows += max(1, -(-used // room))  # ceil
            if rows >= self.COMPOSER_MAX:
                return self.COMPOSER_MAX
        return max(1, rows)

    def _shell_mark(self) -> str:
        """The composer's shell mode, `!!`, `!` or nothing (`shell_mark`)."""
        return shell_mark(self.input.buffer.text)

    def _prompt_fragments(self):
        if mark := self._shell_mark():
            return [("class:shell.mark", f" {mark} ")]
        if self.voice is not None:
            said = self.voice.fragments(not self.input.buffer.text)
            if said:
                return said
        glyph = self.theme.prompt if not self.busy else self.BUSY_PROMPT
        cls = "class:status.val" if not self.busy else "class:status.warn"
        return [(cls, f" {glyph} ")]

    # -- layout -----------------------------------------------------------

    def _rule(self, top: bool):
        """One of the slate's two rules, capped and labelled."""

        return Window(
            height=D.exact(1),
            content=FormattedTextControl(lambda: self._rule_frags(top)),
            dont_extend_height=True,
        )

    def _rule_frags(self, top: bool):
        """A rule as the frame draws it: the opening or the closing one, and in
        shell mode both in the mode's colour (`_shell_rule`)."""
        cols = max(8, self.width())
        # Bottom rule: model · effort in the chrome colour, then the
        # mode as its own coloured fragment.
        frags = self._opening_rule(cols) if top else self._closing_rule(cols)
        return self._shell_rule(frags) if self._shell_mark() else frags

    def _shell_rule(self, frags):
        """Every cell of a rule's chrome in the shell mode's colour."""
        from yvsai.ui import caps

        chrome = set("━ ") | set("".join(caps.CAPS))
        out = []
        for st, tx in frags:
            lit = not st.startswith("class:") and tx and set(tx) <= chrome
            if "class:rule" in st.split() or lit:
                st = "class:shell.mode"
            out.append((st, tx))
        return out

    def _opening_rule(self, cols: int):
        """The opening rule as fragments."""
        from yvsai.ui import caps

        a, b = caps.CAPS[0], caps.CAPS[1]
        if self._pane_meets_composer():
            a, b = caps.CAPS[2], caps.CAPS[3]
        if (
            self._appr is None
            and self._ask is None
            and self._spinner_visible()
        ):
            return self.spinner_fragments()
        label, extra = self._slate_top()
        return self._sheen_frags(
            [("class:rule", caps.rule(a, label, "━", b, cols, extra))]
        )

    def _cap_frags(self, left, right, cols):
        """Assemble a capped rule from styled left/right fragment lists."""
        from yvsai.ui.render import visible_len

        fill = "━"
        used = sum(visible_len(t) for _, t in left) + sum(
            visible_len(t) for _, t in right
        )
        room = cols - used
        if room < 0:
            return None
        return left + [("class:rule", fill * room)] + right

    def _closing_rule(self, cols: int):
        """The closing rule, lit like the opening one (`_sheen_frags`), or in
        shell mode what Enter will do (`_shell_words`)."""
        if mark := self._shell_mark():
            return [("class:rule", self._shell_words(mark, cols))]
        return self._sheen_frags(self._closing_rule_frags(cols))

    def _closing_rule_frags(self, cols: int):
        """The closing rule as fragments, so the mode carries its own colour."""
        from yvsai.ui import caps
        from yvsai.ui.render import visible_len

        a, b = caps.CAPS[2], caps.CAPS[3]
        fill = "━"
        prefix = self.slate()
        mode_text, mode_style = self.slate_mode()

        if not mode_text:
            return [("class:rule", caps.rule(a, prefix, fill, b, cols))]

        lead = f"{a}{fill} {prefix} · " if prefix else f"{a}{fill} "
        trail = f" {fill}{b}"
        room = (
            cols
            - visible_len(lead)
            - visible_len(mode_text)
            - visible_len(trail)
        )
        if room < 0:
            # No room for model + mode. Keep the mode alone if it
            # fits, else fall back to a bare capped rule.
            lead = f"{a}{fill} "
            room = (
                cols
                - visible_len(lead)
                - visible_len(mode_text)
                - (visible_len(trail))
            )
            if room < 0:
                return [("class:rule", caps.rule(a, "", fill, b, cols))]
        return [
            ("class:rule", lead),
            (mode_style, mode_text),
            ("class:rule", f" {fill * room}{fill}{b}"),
        ]

    SHELL_WORDS = {
        "!": "runs here, then the model replies",
        "!!": "runs here, the model sees it later",
    }

    def _shell_words(self, mark: str, cols: int) -> str:
        """The closing rule in shell mode: what Enter will do, in words."""
        from yvsai.ui import caps
        from yvsai.ui.render import visible_len

        a, b = caps.CAPS[2], caps.CAPS[3]
        fill = "━"
        for label in (
            f"{mark} shell · {self.SHELL_WORDS[mark]}",
            f"{mark} shell",
        ):
            if visible_len(f"{a}{fill} {label} {fill}{b}") <= cols:
                return caps.rule(a, label, fill, b, cols)
        return caps.rule(a, "", fill, b, cols)

    def _slate_top(self) -> tuple[str, str]:
        """(label, right-hand slot) for the opening rule when it is NOT busy."""
        if self._appr is not None:
            # With the tool's verb, read off the live row: the same
            # word the band shows for the call that is waiting.
            from yvsai.ui import render as _render

            verb = str((getattr(_render, "_live", None) or {}).get("verb", ""))
            label = f"approve · {verb}" if verb else "approve"
            return label, "hardline" if self._appr_hardline() else ""
        if self._ask is not None:
            return self._ask_label(), ""
        # The palette is not named here.
        return "Ready", self.slate_cost()

    def _appr_hardline(self) -> bool:
        a = self._appr or {}
        return bool(a.get("hardline"))

    def _secret_fragments(self):
        a = self._secret
        if not a:
            return []
        # Focus is re-asserted here rather than only when the modal
        # opens.
        self._grab_focus()
        return [
            ("class:status.warn", "  🔑 "),
            ("class:status", a["label"]),
        ]

    def _secret_hint(self):
        if not self._secret:
            return []
        return [
            ("class:status.sep", "  enter"),
            ("class:status", " save   "),
            ("class:status.sep", "esc"),
            ("class:status", " cancel   "),
            ("class:status.sep", "never echoed, never in history"),
        ]

    def _resolve_secret(self, value) -> None:
        """Close the modal."""
        self._secret_value = value
        self._secret = None
        self._secret_buf.reset()
        self._restore_focus()
        self._secret_event.set()
        self.invalidate()

    def _focus(self, target) -> None:
        """Move the keyboard for a card, unless the user's shell has it."""
        if self.shell_pane.holds_keys():
            return
        self.app.layout.focus(target)

    def _grab_focus(self) -> None:
        try:
            if self.app.layout.current_control is not self._secret_control:
                self._focus(self._secret_control)
        except Exception:  # noqa: BLE001
            pass

    def _on_secret_enter(self) -> None:
        """Enter, while the modal is open."""
        if self.app.layout.current_control is not self._secret_control:
            self._grab_focus()
            self.invalidate()
            return
        self._resolve_secret(self._secret_buf.text)

    def _restore_focus(self) -> None:
        try:
            self._focus(self._typing_home())
        except Exception:  # noqa: BLE001
            pass

    def _typing_home(self):
        """Where the keyboard goes back to once a card is answered, or the
        shell lets it go: a card still waiting for its answer, then an open
        dialog, then the find bar, then the composer."""
        if self._secret is not None:
            return self._secret_control
        if self._ask is not None:
            return self._ask_control
        if self.dialog.is_open:
            return self.dialog.home()
        if self.find.is_open:
            return self.find.window
        return self.input

    def ask_secret(self, label: str, timeout: float = 300.0, done=None):
        """Called from the worker thread."""
        self._cancel_completion()
        # Who asked, by thread: a dialog's own row asks on a thread of
        # its own, and Escape on its card does not stop the turn
        # (`Dialog.owns_secret`).
        self._secret = {"label": label, "by": threading.get_ident()}
        self._secret_value = None
        self._secret_buf.reset()
        self._secret_event.clear()
        self._focus_secret()
        self.invalidate()
        if done is None:
            answered = self._secret_event.wait(timeout)
        else:
            end = time.monotonic() + timeout
            answered = False
            while not done.is_set() and time.monotonic() < end:
                if self._secret_event.wait(0.1):
                    answered = True
                    break
        if not answered:
            self._secret = None
            self._secret_buf.reset()
            self._restore_focus()
            self.invalidate()
            return None
        return self._secret_value

    def _focus_secret(self) -> None:
        """Focus has to move on the event loop, not from this thread."""

        def _go():
            try:
                self._focus(self._secret_control)
            except Exception:  # noqa: BLE001
                pass

        loop = getattr(self.app, "loop", None)
        if loop is None:
            _go()
        else:
            loop.call_soon_threadsafe(_go)

    def _submit_text(self, b) -> None:
        """Hand the buffer to the app."""
        text = b.text.strip()
        if not text:
            return
        whole = pastes.expand(text)
        # Kept for ↑, here and at the next start.
        if whole == text:
            b.append_to_history()
        else:
            kept = b.history.get_strings()
            if not kept or kept[-1] != whole:
                b.history.append_string(whole)
            # Where its pastes sit, for a resume in another
            # process.
            pastes.note(whole)
        b.reset()
        self._follow = True
        if self.selection.clear():
            self.invalidate()
        if self.on_submit:
            self.on_submit(whole)

    # ------------------------------------------------------------ palette

    def _pane_meets_composer(self) -> bool:
        """The shell's last row sits directly on the composer's rule."""
        return (
            self.shell_pane.is_open()
            and self._secret is None
            and self._ask is None
            and self._appr is None
            and self._aside is None
            and not self._help
            and not self._palette_open()
            and self.input.buffer.complete_state is None
            and self._plan_height() == 0
            and self._queue_height() == 0
            and not self.slots["bar"]
        )

    def _palette_open(self) -> bool:
        """Derived, never stored."""
        b = self.input.buffer
        return self._palette.open_for(b.text, multiline="\n" in b.text)

    def _palette_sync(self) -> list[Item]:
        """Resolve the rows for the current buffer text."""
        text = self.input.buffer.text
        self._palette.sync(text)
        try:
            rows = list(self._palette_items(text))
        except Exception:  # noqa: BLE001
            rows = []  # the composer down with it
        self._palette_rows = rows
        return rows

    # --------------------------------------------------------------- help

    def _status_line(self):
        """State on the left, the keys that apply on the right."""
        from yvsai.ui.render import visible_len

        def vis(frags) -> int:
            return sum(visible_len(t) for _c, t in frags)

        def keys_for(bindings) -> list[tuple[str, str]]:
            out: list[tuple[str, str]] = []
            for b in bindings:
                out += [
                    ("class:status.val", f"  {b.key} "),
                    ("class:status.sep", b.what),
                ]
            return out

        cols = self.width()
        # The transcript's width beside it: the side column narrows the
        # window the rows land in
        body = self.body_width()
        # A resize is noticed HERE because this already runs every
        # repaint and already needed the width.
        if (cols, body) != self._last_cols:
            self._last_cols = (cols, body)
            # Every row is drawn again at the new width below, so a
            # selection's columns name other text from here on.
            if self.selection.clear():
                self.invalidate()
            from yvsai.ui import render

            # First, because everything below draws through it:
            # rich crops at the Console's width and that is fixed
            # when the Console is built, which is at boot.
            render.resized()
            self._reflow_soon()

        # One column short of the terminal, not flush to it.
        budget = max(1, cols - 1)

        left = list(self.status())
        shown = self._footer_words(keymap.footer(self.context()))
        keys = keys_for(shown)
        # Drop from the end until it fits. footer() is ranked, so the
        # last to go is the one this state is actually about
        while shown and vis(left) + vis(keys) + 1 > budget:
            shown.pop()
            keys = keys_for(shown)
        gap = budget - vis(left) - vis(keys)
        return left + [("class:status.sep", " " * max(0, gap))] + keys

    def _reflow_soon(self) -> None:
        """Draw the feed again at the new width once the window stops moving."""
        if not self._app_running():
            self._reflow()
            return
        if self._reflow_at is not None:
            self._reflow_at.cancel()
        self._owed = None
        self._reflow_at = self.app.loop.call_later(
            self.REFLOW_SETTLE, self._reflow
        )

    def _reflow(self) -> None:
        from yvsai.ui import render

        self._reflow_at = None
        self._owed = None
        tr = self.transcript
        cols = render.width()
        n = len(tr.lines)
        view = max(1, self.height())
        if not self._app_running():
            lo, hi = 0, n
        elif self._follow:
            total = tr.line_count()
            lo, hi = tr.line_at_row(max(0, total - 3 * view))[0], n
        else:
            at = self.body.vertical_scroll
            lo = tr.line_at_row(max(0, at - 2 * view))[0]
            hi = tr.line_at_row(at + 3 * view)[0] + 1
        self._redraw_range(cols, lo, hi, bodies=True)
        self.reflows += 1
        if lo > 0 or hi < n:
            self._owed = (cols, tr.cuts, lo, hi)
            self._next_slice()

    def _app_running(self) -> bool:
        app = getattr(self, "app", None)
        return bool(app is not None and app.is_running and app.loop)

    def _next_slice(self) -> None:
        """Schedule the next slice of what a resize left owed, if any."""
        if self._owed is None or not self._app_running():
            return
        self.app.loop.call_soon(self._draw_slice)

    def _draw_slice(self) -> None:
        """Draw the next `REFLOW_SLICE` lines a resize left at the old width:
        above the view, nearest first, then below it."""
        from yvsai.ui import render

        owed = self._owed
        if owed is None:
            return
        cols, cuts, lo, hi = owed
        tr = self.transcript
        if cuts != tr.cuts or cols != render.width():
            self._owed = None
            self._reflow()
            return
        n = len(tr.lines)
        if lo > 0:
            a, b = max(0, lo - self.REFLOW_SLICE), lo
            lo = a
        elif hi < n:
            a, b = hi, min(n, hi + self.REFLOW_SLICE)
            hi = b
        else:
            self._owed = None
            return
        self._redraw_range(cols, a, b, bodies=False)
        self._owed = (cols, cuts, lo, hi) if (lo > 0 or hi < n) else None
        self._next_slice()

    def _redraw_range(self, cols: int, lo: int, hi: int, bodies: bool) -> None:
        from yvsai.ui import render

        pin = None
        if not self._follow:
            pin = self.transcript.line_at_row(self.body.vertical_scroll)
        with render.drawing_at(cols):
            self._redraw_all(cols, lo, hi, bodies)
        if pin is not None:
            self.body.vertical_scroll = self.transcript.row_of_line(*pin)
        self.invalidate()

    def _redraw_all(
        self, width: int, lo: int = 0, hi: int | None = None, bodies=True
    ) -> None:
        from yvsai.ui import render

        def body(src, w, kind):
            return render.rebake_body(src, self.theme, w, kind)

        self.transcript.rebake(
            width,
            lambda row, w: render.rebake_row(row, self.theme, w),
            body if bodies else None,
            lo=lo,
            hi=hi,
        )

    def _footer_words(self, shown: list) -> list:
        """The keymap's rows, with the words that depend on state."""
        from dataclasses import replace

        ctx = self.context()
        if ctx is keymap.Ctx.IDLE and self._column_tab():
            # K3: Tab goes into the side column now, and says so.
            tab = keymap.Key("tab", "column", "column", (ctx,), rank=2)
            rest = [b for b in shown if b.key != "tab"]
            shown = (rest[:1] + [tab] + rest[1:])[: max(len(shown), 2)]
        if ctx is keymap.Ctx.DIALOG and self.dialog.is_slider():
            spec = self.dialog.spec
            levels = bool(self.dialog.rows())
            out = []
            for b in shown:
                if b.key == "esc":
                    out.append(
                        replace(b, what="cancel" if levels else "close")
                    )
                elif b.key == "↑↓ ←→" and levels:
                    out.append(replace(b, key="←→", what="adjust"))
                elif b.key == "enter" and levels:
                    out.append(replace(b, what=spec.use))
            return out
        if ctx is keymap.Ctx.DIALOG:
            # The panel's own key line, word for word
            return [
                keymap.Key(k, w, "palette", (ctx,))
                for k, w in self.dialog.keys()
            ]
        if ctx is keymap.Ctx.BANG:
            # A shell line: Enter runs it, and Escape leaves only a
            # mark with nothing after it, so it is offered only
            # then
            bare = self.input.buffer.text == self._shell_mark()
            return [
                replace(b, what="run") if b.key == "enter" else b
                for b in shown
                if b.key != "esc" or bare
            ]
        if ctx is keymap.Ctx.SECRET and self.dialog.owns_secret():
            # A dialog's own paste: Escape cancels it and stops
            # nothing.
            return [
                replace(b, what="cancel") if b.key == "esc" else b
                for b in shown
            ]
        if ctx in (keymap.Ctx.QUESTION, keymap.Ctx.APPROVAL):
            # A card's own key line, word for word, the dialogs'
            # rule
            return [
                keymap.Key(k, w, "answering", (ctx,))
                for k, w in self._card_keys()
            ]
        return shown

    def attach_voice(self, backend) -> None:
        """Push-to-talk, with its hops onto this screen's loop: a transcription
        finishes on a thread and is written into the composer here, and the
        recording's timer runs here."""
        from yvsai.ui.voicebar import VoiceBar

        def post(fn):
            loop = getattr(self.app, "loop", None)
            if loop is None:
                fn()
            else:
                loop.call_soon_threadsafe(fn)

        def later(delay, fn):
            loop = getattr(self.app, "loop", None)
            if loop is not None:
                loop.call_soon_threadsafe(loop.call_later, delay, fn)

        self.voice = VoiceBar(self, backend, post=post, later=later)

    def _voice_live(self) -> str:
        v = self.voice
        return v.live_text() if v is not None else ""

    def _voice_retry(self, b) -> bool:
        """↑ or Enter on an empty composer while a failed transcription's
        sentence stands: hear the kept audio again."""
        v = self.voice
        if v is None or b.text or v.failed is None:
            return False
        return v.retry()

    def context(self) -> keymap.Ctx:
        """What is in front of you, in the order Escape already answers in."""
        # First: while the shell holds the keyboard every key is the
        # shell's, a card's included, and the footer says how to leave.
        if self.shell_pane.holds_keys():
            return keymap.Ctx.SHELL
        if self._secret is not None:
            return keymap.Ctx.SECRET
        if self._appr is not None:
            return keymap.Ctx.APPROVAL
        if self._ask is not None:
            return keymap.Ctx.QUESTION
        if self.voice is not None and self.voice.active:
            return keymap.Ctx.VOICE
        if self.dialog.is_open:
            return keymap.Ctx.DIALOG
        if self.find.is_open:
            return keymap.Ctx.FIND
        if self._aside is not None:
            return self._aside.get("ctx") or keymap.Ctx.ASIDE
        if self._help:
            return keymap.Ctx.HELP
        if self._palette_open():
            return keymap.Ctx.PALETTE
        if self._over_view() is not None:
            return keymap.Ctx.BOARD
        if self._column_has_keys():
            return keymap.Ctx.COLUMN
        # Below the views: one opened over the transcript is what you
        # are looking at, and the board stands in for the transcript
        if self._selection_live():
            return keymap.Ctx.SELECTION
        if self._toast_standing():
            return keymap.Ctx.TOAST
        if self.busy:
            return keymap.Ctx.BUSY
        # A shell line in the composer: Enter runs it, and the resting
        # keys type text there.
        if self._shell_mark():
            return keymap.Ctx.BANG
        return keymap.Ctx.IDLE

    def _over_view(self):
        """The view in `over` that takes keys or None."""
        over = self.slots["over"]
        view = over[-1] if over else None
        return view if getattr(view, "takes_keys", False) else None

    def _column_has_keys(self) -> bool:
        """Drawn no more it gives them back here."""
        side = self.side
        if side is None or not side.focused:
            return False
        if not side.can_focus(self.width()):
            side.focused = False
            return False
        return not (
            self._secret is not None
            or self._appr is not None
            or self._ask is not None
            or self._aside is not None
            or self._help
            or self._palette_open()
            or self.dialog.is_open
            or self.find.is_open
            or self._over_view() is not None
        )

    def _column_tab(self) -> bool:
        """Tab would move the keyboard into the side column: it is drawn, the
        composer is empty with no completion, and nothing is in front."""
        side = self.side
        if side is None or side.focused or not side.can_focus(self.width()):
            return False
        b = self.input.buffer
        return not (
            b.text
            or b.complete_state
            or self._secret is not None
            or self._appr is not None
            or self._ask is not None
            or self._aside is not None
            or self._help
            or self._palette_open()
            or self.dialog.is_open
            or self.find.is_open
            or self._over_view() is not None
        )

    def _toast_standing(self) -> bool:
        """A peer's message waiting in the corner (`ui/toasts.py`), and nothing
        running: then Escape takes it, a view's rung."""
        if self.busy:
            return False
        try:
            return (
                self.toasts is not None and self.toasts.standing() is not None
            )
        except Exception:  # noqa: BLE001
            return False

    def corner_free(self) -> bool:
        """Whether the corner's toasts may be drawn: nothing in front of the
        transcript but the transcript."""
        return self.context() in (
            keymap.Ctx.IDLE,
            keymap.Ctx.BUSY,
            # A shell line is the composer, not a view over the
            # transcript.
            keymap.Ctx.BANG,
            keymap.Ctx.TOAST,
            # A selection is the transcript, and the toast that
            # says what it copied has to be seen while it is still
            # highlighted.
            keymap.Ctx.SELECTION,
        )

    # The aside's body, in rows. Six is enough to read a paragraph and
    # small enough that the transcript above it is still the screen.
    ASIDE_ROWS = 6

    @property
    def _aside(self) -> dict | None:
        return self.__dict__.get("_aside_panel")

    @_aside.setter
    def _aside(self, panel: dict | None) -> None:
        """Every way a panel goes passes here and a panel shown with `on_close`
        is told, once."""
        old = self.__dict__.get("_aside_panel")
        self.__dict__["_aside_panel"] = panel
        if old is None or old is panel:
            return
        told = old.pop("on_close", None)
        if told is not None:
            try:
                told()
            except Exception:  # noqa: BLE001
                pass

    # Margin on each side.
    ASIDE_INSET = 3

    def show_aside(
        self,
        title: str,
        text: str,
        rows: int | None = None,
        wrap: bool = True,
        pick=None,
        tabs: list[tuple] | None = None,
        on_close=None,
        markdown: bool = False,
        on_move=None,
        start: int = 0,
    ) -> dict:
        """Hold something over the session instead of writing it into it."""
        room = max(3, self.height() - 8)
        if rows is None or rows > room:
            rows = min(rows or self.ASIDE_ROWS, room)
        from yvsai.ui.render import visible_len

        width = max(20, self.width() - 2 * self.ASIDE_INSET - 4)

        def fit(rows):
            """Crop to the panel, never wider."""
            return [
                r if visible_len(r) <= width else r[: max(0, width - 1)] + "…"
                for r in rows
            ]

        lines = self._aside_lines(text, wrap, markdown)
        if tabs:
            tabs = [(t_[0], fit(t_[1]), *t_[2:]) for t_ in tabs]
            lines = list(tabs[0][1])
            # A tab may carry its own action: the servers you can
            # toggle, the logs you can only read.
            if len(tabs[0]) > 2:
                pick = tabs[0][2]
        panel = {
            "title": title,
            "lines": lines,
            "off": 0,
            "rows": max(1, rows or self.ASIDE_ROWS),
            # A panel you CHOOSE from rather than only read.
            "pick": pick,
            "sel": max(0, min(start, len(lines) - 1)) if pick else None,
            # Views behind one name. `tabs` is [(name, lines)] and
            # `lines` above is whichever is showing; left and right
            # change it. Tabs are VIEWS, never actions.
            "tabs": tabs,
            "tab": 0,
            "wrap": wrap,
            "markdown": markdown,
        }
        if on_close is not None:
            panel["on_close"] = on_close
        if on_move is not None:
            panel["on_move"] = on_move
        if pick and panel["sel"]:
            panel["off"] = max(0, panel["sel"] - panel["rows"] + 1)
        self._aside = panel
        self.invalidate()
        return panel

    def _aside_lines(
        self, text: str, wrap: bool = True, markdown: bool = False
    ) -> list[str]:
        """A panel's text as the rows it draws, at the panel's width."""
        from yvsai.ui.render import markdown_rows, visible_len, wrap_rendered

        width = max(20, self.width() - 2 * self.ASIDE_INSET - 4)
        if markdown:
            return markdown_rows(text or "", self.theme, width)
        lines: list[str] = []
        for para in (text or "").split("\n"):
            if wrap:
                lines.extend(wrap_rendered(para, width) or [""])
            elif visible_len(para) > width:
                lines.append(para[: max(0, width - 1)] + "…")
            else:
                lines.append(para)
        return lines

    def update_aside(
        self, panel: dict, title: str | None = None, text: str | None = None
    ) -> bool:
        """Replace the title or text of `panel` while it is the one showing;
        False, and nothing drawn, once it is not."""
        if panel is None or self._aside is not panel:
            return False
        if title is not None:
            panel["title"] = title
        if text is not None:
            panel["lines"] = self._aside_lines(
                text, panel.get("wrap", True), panel.get("markdown", False)
            )
            top = max(0, len(panel["lines"]) - panel["rows"])
            panel["off"] = min(panel["off"], top)
        self.invalidate()
        return True

    def close_aside(self, title_prefix: str | None = None) -> None:
        """Close the panel: optionally only when it is the one named, so a
        stale pairing QR is dismissed the moment pairing lands without yanking
        away a panel the user happened to open for something else."""
        a = self._aside
        if a is None:
            return
        if title_prefix and not str(a.get("title", "")).startswith(
            title_prefix
        ):
            return
        self._aside = None
        self.invalidate()

    def _open_jobs(self) -> bool:
        """The jobs panel, selectable."""
        try:
            rows = list(self._jobs_items())
        except Exception:  # noqa: BLE001
            rows = []
        if not rows:
            return False
        ids = [r[0] for r in rows]
        self.show_aside(
            "jobs",
            "\n".join(r[1] for r in rows),
            rows=min(10, len(rows)),
            wrap=False,
            pick=lambda i: (
                self.on_submit(f"/jobs {ids[i]}") if self.on_submit else None
            ),
        )
        return True

    def _aside_scroll(self, n: int) -> None:
        """Arrows move the selection when there is one, else the window."""
        a = self._aside
        if not a:
            return
        top = max(0, len(a["lines"]) - a["rows"])
        if a.get("sel") is None:
            a["off"] = max(0, min(top, a["off"] + n))
            self.invalidate()
            return
        was = a["sel"]
        a["sel"] = max(0, min(len(a["lines"]) - 1, a["sel"] + n))
        # Follow it. The offset only moves when the selection would
        # leave the window, so a short list never scrolls at all.
        a["off"] = max(min(a["off"], a["sel"]), a["sel"] - a["rows"] + 1, 0)
        a["off"] = min(a["off"], top)
        if a["sel"] != was and a.get("on_move") is not None:
            try:
                a["on_move"](a["sel"])
            except Exception:  # noqa: BLE001
                pass
        self.invalidate()

    def _aside_tab(self, n: int) -> bool:
        """Move to the next view."""
        a = self._aside
        tabs = a and a.get("tabs")
        if not tabs or len(tabs) < 2:
            return False
        a["tab"] = (a["tab"] + n) % len(tabs)
        cur = tabs[a["tab"]]
        a["lines"] = list(cur[1])
        # Each view brings its own action, or none. Carrying the
        # previous tab's over would run a server toggle against a row
        # of log text.
        a["pick"] = cur[2] if len(cur) > 2 else None
        # A new view starts at its own top. Carrying the offset over
        # lands you halfway down a list you have not seen.
        a["off"] = 0
        a["sel"] = 0 if a.get("pick") else None
        self.invalidate()
        return True

    def _aside_pick(self) -> bool:
        """Choose the highlighted row."""
        a = self._aside
        if not a or a.get("pick") is None or a.get("sel") is None:
            return False
        fn, i = a["pick"], a["sel"]
        title, tab = a["title"], a.get("tab", 0)
        self._aside = None
        self.invalidate()
        try:
            fn(i)
        except Exception:  # noqa: BLE001
            pass
        b = self._aside
        if b is not None and b["title"] == title:
            if b.get("tabs"):
                b["tab"] = min(tab, len(b["tabs"]) - 1)
                cur = b["tabs"][b["tab"]]
                b["lines"] = list(cur[1])
                b["pick"] = cur[2] if len(cur) > 2 else None
            if b.get("sel") is not None:
                b["sel"] = max(0, min(i, len(b["lines"]) - 1))
                b["off"] = max(0, b["sel"] - b["rows"] + 1)
            self.invalidate()
        return True

    def _aside_height(self) -> int:
        a = self._aside
        if not a:
            return 0
        return min(a["rows"], len(a["lines"])) + 2  # two rules

    def _aside_fragments(self):
        """A panel in the dialog's frame (the picker design): its name in the
        title rule with the count beside it, the rows boxed, the keys in words
        on the floor."""
        from yvsai.ui import dialog_look as L

        a = self._aside
        if not a:
            return []
        pad = " " * self.ASIDE_INSET
        w = max(12, self.width() - 2 * self.ASIDE_INSET)
        inner = w - 4
        rows, off = a["lines"], a["off"]
        shown = a["rows"]
        end = min(off + shown, len(rows))
        # The count beside the title, where the dialog puts its
        # subtitle.
        pos = f"{off + 1}–{end} of {len(rows)}" if len(rows) > shown else ""
        # The views ride the rule too. The active one is bracketed
        # rather than coloured: under NO_COLOR a colour says nothing.
        tabs = a.get("tabs") or []
        said = []
        if len(tabs) > 1:
            said.append(
                " ".join(
                    f"[{tab[0]}]" if i == a["tab"] else tab[0]
                    for i, tab in enumerate(tabs)
                )
            )
        if pos:
            said.append(pos)
        out = [("", pad)]
        out += L.top_rule(a["title"], " · ".join(said), [], w)
        out.append(("", "\n"))
        # The frame's left side IS the scrollbar: a thicker cell where
        # you are costs no columns, and the side is drawn either way.
        span = max(1, round(shown * shown / max(len(rows), 1)))
        head = round(off * shown / max(len(rows), 1))
        sel = a.get("sel")
        for i, ln in enumerate(rows[off:end]):
            bar = "▐" if head <= i < head + span else "│"
            here = sel is not None and off + i == sel
            # A shape as well as a style. The panel is drawn with
            # one class per row, and a highlight that is only a
            # colour says nothing where colour says nothing.
            base = "class:appr.sel" if here else "class:appr"
            out.append(("class:rule", pad + bar + ("▸" if here else " ")))
            if a.get("markdown") and "\x1b" in ln:
                used = 0
                for style, piece, *_ in to_formatted_text(ANSI(ln)):
                    if "ZeroWidthEscape" in style:
                        continue
                    used += _vlen(piece)
                    style = f"{base} {style}".strip()
                    if out and out[-1][0] == style:
                        out[-1] = (style, out[-1][1] + piece)
                    else:
                        out.append((style, piece))
            else:
                used = _vlen(ln)
                out.append((base, ln))
            # The highlight runs to the frame, and the frame
            # closes.
            out.append((base, " " * max(0, inner - used)))
            out.append(("class:rule", " │"))
            out.append(("", "\n"))
        pick = a.get("pick")
        keys = [("↑/↓", "to navigate" if pick else "to scroll")]
        if pick:
            keys.append(("Enter", "to choose"))
        if len(tabs) > 1:
            keys.append(("←/→", "for the next view"))
        keys.append(("Esc", "to close"))
        words = L.key_line(keys, max(0, w - 5))
        out += [
            ("class:card.shade", pad + "└╴"),
            ("class:picker.keys", words),
            (
                "class:card.shade",
                "╶" + "─" * max(0, w - 4 - _vlen(words)) + "┘",
            ),
        ]
        return out

    def _help_shape(self) -> tuple[int, int]:
        """How many columns, and how many lines that costs."""
        items = list(keymap.groups().items())
        avail = max(4, self.height() - HELP_CHROME)

        def lines_for(cols: int) -> int:
            n = 1  # the "esc close" footer
            for i in range(0, len(items), cols):
                chunk = items[i : i + cols]
                n += 1 + max(len(v) for _n, v in chunk) + 1
            return n

        # A column is as wide as its widest cell, so no description is
        # cropped
        widest = max(1, min(4, self.width() // (self._help_cell_w() + 2)))
        best = (widest, lines_for(widest))
        for cols in range(widest, 0, -1):
            n = lines_for(cols)
            if n <= avail:
                return cols, n
            if n < best[1]:
                best = (cols, n)
        # Nothing fits. Take the shortest, capped.
        return best[0], min(best[1], avail)

    @staticmethod
    def _help_cell_w() -> int:
        """The widest key row: an 11-cell key column, the description, a
        leading space."""
        return max(
            1 + max(11, _vlen(b.key)) + _vlen(b.what) for b in keymap.BINDINGS
        )

    def _help_height(self) -> int:
        return self._help_shape()[1]

    def _help_fragments(self):
        """Every key, grouped."""
        out: list[tuple[str, str]] = []
        width = self.width()
        cols = self._help_shape()[0]
        col_w = max(self._help_cell_w() + 1, width // cols - 2)
        items = list(keymap.groups().items())

        def cell(text: str) -> str:
            # One column's worth, cropped and padded in CELLS.
            text = _fit(text, col_w - 1)
            return text + " " * (col_w - 1 - _vlen(text))

        budget = self._help_height()
        chunks = [items[i : i + cols] for i in range(0, len(items), cols)]
        needs = [1 + max(len(v) for _n, v in c) + 1 for c in chunks]
        # A cut writes its notice on a line of its own above the
        # closing one, so it has to leave room for it.
        notice = 0 if 1 + sum(needs) <= budget else 1
        used = 1  # the closing line
        for chunk, need in zip(chunks, needs, strict=True):
            if used + need + notice > budget:
                out.append(
                    (
                        "class:status.warn",
                        "  … more keys than fit — /help, or a taller window",
                    )
                )
                out.append(("", "\n"))
                out.append(("class:status.sep", "  esc close"))
                return out
            used += need
            out.append(("class:status.sep", " "))
            for name, _rows in chunk:
                out.append(("class:status.val bold", cell(f" {name.upper()}")))
            out.append(("", "\n"))
            for r in range(max(len(v) for _n, v in chunk)):
                out.append(("class:status.sep", " "))
                for _name, rows in chunk:
                    if r < len(rows):
                        b = rows[r]
                        gap = " " * max(0, 11 - _vlen(b.key))
                        text = f" {b.key}{gap}{b.what}"
                    else:
                        text = ""
                    out.append(("class:status", cell(text)))
                out.append(("", "\n"))
            out.append(("", "\n"))
        out.append(
            ("class:status.sep", "  esc close   /help for the commands")
        )
        return out

    PALETTE_BODY = MAX_ROWS + 1
    # The highlighted row's sentence wraps under its own column, to this
    # many lines at most, the last ending in an ellipsis where it is cut
    PALETTE_WRAP = 3

    def _palette_budget(self) -> int:
        """Lines the list may take inside its frame: PALETTE_BODY, and on a
        short terminal what leaves the composer its four rows, the frame its
        two and the transcript three."""
        try:
            h = int(self.height())
        except Exception:  # noqa: BLE001
            h = 24
        return max(4, min(self.PALETTE_BODY, h - 9))

    def _palette_where(self, text: str):
        """(the way down, the level's own text, what filters it): `/` and what
        follows the slash at the first level; `Commands › /provider`,
        `/provider ` and what follows the space at the second."""
        word, arg, spaced = self._palette.parse(text)
        if not spaced:
            return [], "/", word
        if " " in arg:
            sub, _, subarg = arg.partition(" ")
            return ["Commands", f"/{word}", sub], f"/{word} {sub} ", subarg
        return ["Commands", f"/{word}"], f"/{word} ", arg

    def _palette_total(self, level: str) -> int | None:
        """How many rows the level holds unfiltered, asked of the provider once
        while the palette is open (`Palette.totals`)."""
        totals = self._palette.totals
        if level not in totals:
            try:
                totals[level] = len(list(self._palette_items(level)))
            except Exception:  # noqa: BLE001
                totals[level] = None
        return totals[level]

    def _palette_count(self, rows, level: str, query: str) -> str:
        """The top rule's subtitle, in the kit's words: the first level
        unfiltered says what it holds ("84 commands · 30 skills"), as `/help`'s
        dialog does."""
        if query:
            total = self._palette_total(level)
            return f"{len(rows)} of {total}" if total else f"{len(rows)}"
        if level != "/":
            return ""
        from yvsai.ui import palette as P

        self._palette.totals[level] = len(rows)
        counts = {}
        for r in rows:
            counts[r.group] = counts.get(r.group, 0) + 1
        skills = counts.pop(P.SKILLS, 0)
        flows = counts.pop(P.WORKFLOWS, 0)
        out = []
        for n, noun in (
            (sum(counts.values()), "command"),
            (skills, "skill"),
            (flows, "workflow"),
        ):
            if n:
                out.append(f"{n} {noun}{'' if n == 1 else 's'}")
        return " · ".join(out)

    def _palette_field(self, row: Item, inner: int) -> list:
        """A command that wants words, as a dialog draws a field: what the
        command does, muted, then what goes in it as the field's label."""
        from yvsai.ui import dialog_look as L
        from yvsai.ui import palette as P
        from yvsai.ui.dialog import one_line

        out = []
        if one_line(row.about):
            out += [[(L.DESC, ln)] for ln in L.sentence(row.about, inner, 2)]
        label = P.capital(one_line(row.prompt))
        out.append([("class:picker.fact", L.crop(label, inner))])
        return out

    def _palette_body(self, rows, text: str, inner: int) -> list:
        """The lines inside the frame, as the kit draws a list."""
        from yvsai.ui import dialog_look as L
        from yvsai.ui import palette as P

        word, _arg, spaced = self._palette.parse(text)
        _crumbs, _level, query = self._palette_where(text)
        # `spaced` matters, not just the prompt.
        if spaced and len(rows) == 1 and rows[0].prompt:
            return self._palette_field(rows[0], inner)
        if not rows:
            if query:
                said = L.nothing("" if spaced else "Search commands…", query)
            else:
                said = "Nothing to choose here"
            return [[(L.DESC, L.crop("  " + said, inner))]]

        # A heading when the group changes, and only when nothing is
        # typed. A filtered result is already a short list, and a
        # header over three rows is chrome.
        heads = not word and not spaced
        ptr = L.cells(L.POINTER)
        gap = L.cells(L.GAP)
        names = [P.name_and_args(r) for r in rows]
        widest = max(
            L.cells(n) + (L.cells(a) + 1 if a else 0) for n, a in names
        )
        lw = max(1, min(widest, (inner - ptr) // 2))
        marks = [
            {"list": L.CHEVRON, "words": L.ELLIPSIS}.get(r.leads(spaced), "")
            for r in rows
        ]
        sw = 2 if any(marks) else 0
        room = inner - ptr - lw - gap - sw
        sel = max(0, min(self._palette.index, len(rows) - 1))
        wrap = []
        if room > 0:
            wrap = L.sentence(rows[sel].said, room, self.PALETTE_WRAP)
        wrap = wrap or [""]

        def size(rs, i, first) -> int:
            h = len(wrap) if i == sel else 1
            return h + (1 if heads and P.heading_at(rs, i, first) else 0)

        n = self._palette_budget()
        off, last = L.window(rows, sel, self._palette.off, n, size)
        self._palette.off = off
        out = []
        if off > 0:
            out.append([(L.DESC, L.crop(f"  ↑ {off} more", inner))])
        for i in range(off, last + 1):
            r, here = rows[i], i == sel
            g = P.heading_at(rows, i, off) if heads else ""
            if g:
                out.append(
                    [("class:picker.group", L.crop(P.heading(g), inner))]
                )
            name, args = names[i]
            line = [("class:picker.ptr", L.POINTER) if here else ("", "  ")]
            shown = L.crop_mid(name, lw)
            style = "class:picker.label.on" if here else "class:picker.label"
            line.append((style, shown))
            used = L.cells(shown)
            if args and lw - used > 1:
                a = L.crop(args, lw - used - 1)
                line.append((L.DESC, " " + a))
                used += 1 + L.cells(a)
            line.append(("", " " * (lw - used)))
            used = ptr + lw
            if room > 0:
                if here:
                    desc = wrap[0]
                elif L.cells(r.said) <= room:
                    desc = r.said
                elif marks[i] == L.ELLIPSIS:
                    # Beside the field's `…` a cut stops on
                    # a word, or the row ends "Und… …" (the
                    # kit's own rule).
                    desc = L.word_cut(r.said, room - 1)
                else:
                    desc = L.word_cut(r.said, room - 1) + L.ELLIPSIS
                if desc:
                    line += [("", L.GAP), (L.DESC, desc)]
                    used += gap + L.cells(desc)
            if marks[i]:
                line += [
                    ("", " " * max(0, inner - used - 1)),
                    (L.DESC, marks[i]),
                ]
            out.append(line)
            # Continuations hang under the sentence, not under the
            # label
            if here:
                lead = " " * (ptr + lw + gap)
                out += [[("", lead), (L.DESC, w)] for w in wrap[1:]]
        if last < len(rows) - 1:
            more = len(rows) - 1 - last
            out.append([(L.DESC, L.crop(f"  ↓ {more} more", inner))])
        return out

    def _palette_lines(self) -> list:
        """Every line of the palette, its frame included, as fragment lists:
        the one computation the height and the drawing both read, so the box is
        exactly as tall as what is drawn in it."""
        from yvsai.ui import dialog_look as L

        rows = self._palette_sync()
        text = self.input.buffer.text
        cols = max(24, self.width())
        inner = cols - 4
        crumbs, level, query = self._palette_where(text)
        body = self._palette_body(rows, text, inner)
        sub = ""
        if not (crumbs and len(rows) == 1 and rows[0].prompt):
            sub = self._palette_count(rows, level, query)
        top = L.top_rule("Commands", sub, crumbs, cols, self._rim)
        return [top, *(L.framed(b, inner) for b in body), L.floor(cols)]

    def _palette_height(self) -> int:
        """Exactly the lines the list draws, frame included."""
        # Resolve, do not read.
        return len(self._palette_lines())

    def _palette_fragments(self):
        """Draw whatever the provider returned, in the picker kit's look."""
        out: list[tuple[str, str]] = []
        for i, line in enumerate(self._palette_lines()):
            if i:
                out.append(("", "\n"))
            out.extend(line)
        # No legend here: the keys are the status line's
        return out

    APPR_CMD_LINES = 10

    # The most the expanded plan may take. A list is capped at MAX_ITEMS
    # (20) and twenty rows above the composer is not a strip, it is a
    # second window.
    PLAN_ROWS = 9

    def _plan_items(self) -> list[dict]:
        try:
            todo = self._plan()
        except Exception:  # noqa: BLE001
            return []
        # Flattened, with children carrying a lead.
        items: list[dict] = []
        for i in list(getattr(todo, "items", []) or []):
            kids = i.get("steps") or []
            items.append({**i, "lead": ""})
            for k in kids:
                items.append({**k, "lead": "  "})
        # A finished plan takes its row away with an empty one. Absence
        # is the signal here, the same rule as a healthy machine
        # showing no temperature mark.
        return [] if all(i.get("state") == "done" for i in items) else items

    def _goal_row(self):
        """(text, age) for the goal, or None."""
        try:
            goal = self._goal()
        except Exception:  # noqa: BLE001
            return None
        text = getattr(goal, "text", "")
        if not text:
            return None
        from yvsai.store import goals as store

        # A goal with no PROOF has nothing to be checked against, and
        # "done" then means whatever the model decides it means.
        age = store.age_label(goal)
        if not getattr(goal, "proof", ""):
            age = f"no proof  {age}".strip()
        return str(text), age

    def _column_full(self) -> bool:
        """The full side column is showing, and with it the goal and the todos:
        the strip above the composer would say them a second time."""
        side = getattr(self, "side", None)
        if side is None:
            return False
        try:
            return side.state(self.width()) == "full"
        except Exception:  # noqa: BLE001
            return False

    # Rows of queued messages above the composer before the rest are
    # counted (`+2 more`).
    QUEUE_ROWS = 3

    def _queue_view(self) -> list:
        """What is queued, as the Repl says it (`Repl._queue_view`): a list of
        (line, waits for the turn's end)."""
        if self.queued is None:
            return []
        try:
            return list(self.queued() or [])
        except Exception:  # noqa: BLE001
            return []

    def _queue_shown(self, n: int) -> int:
        """How many queued messages get a row: `QUEUE_ROWS` at most, and one on
        a window too short for more, so the composer and a few rows of the
        conversation keep their room."""
        room = 3 if self.height() >= 20 else 1
        return min(n, room, self.QUEUE_ROWS)

    def _queue_height(self) -> int:
        items = self._queue_view()
        if not items:
            return 0
        shown = self._queue_shown(len(items))
        return shown + (1 if len(items) > shown else 0) + 1

    def _queue_fragments(self):
        """The queue above the composer: a row a message, its first line cut to
        the width and a paste as its token (`pastes.collapse`), a command
        saying it waits for the turn's end, then the keys in words."""
        from yvsai.ui import dialog_look

        items = self._queue_view()
        if not items:
            return []
        cols = max(20, self.width())
        lead = "    "
        out: list[tuple[str, str]] = []
        shown = self._queue_shown(len(items))
        for text, waits in items[:shown]:
            words = pastes.collapse(str(text)).strip()
            first, _, rest = words.partition("\n")
            right = "after this turn" if waits else ""
            room = cols - _vlen(lead) - 2 - (_vlen(right) + 2 if right else 0)
            body = first.rstrip() + (" …" if rest.strip() else "")
            if _vlen(body) > room:
                body = _fit(body, max(0, room - 1)) + "…"
            pad = " " * max(1, room - _vlen(body) + (2 if right else 0))
            out += [
                ("class:plan.mark", f"{lead}◷ "),
                ("class:plan.dim", body),
            ]
            if right:
                out.append(("class:plan.dim", f"{pad}{right}"))
            out.append(("", "\n"))
        if len(items) > shown:
            out += [
                ("class:plan.dim", f"{lead}  +{len(items) - shown} more"),
                ("", "\n"),
            ]
        pairs = [("↑", "to edit")]
        if self.busy:
            pairs.append(("Esc", "to stop and send now"))
        keys = dialog_look.key_line(
            pairs,
            cols - _vlen(lead) - 2,
            short={"to stop and send now": "send"},
        )
        out.append(("class:plan.dim", f"{lead}  {keys}"))
        return out

    def _plan_height(self) -> int:
        if self._column_full():
            return 0
        rows = 1 if self._goal_row() else 0
        items = self._plan_items()
        if not items:
            return rows
        return rows + (
            min(self.PLAN_ROWS, len(items)) if self._plan_open else 1
        )

    def _plan_fragments(self):
        if self._column_full():
            return []
        items = self._plan_items()
        goal = self._goal_row()
        if not items and not goal:
            return []
        t = self.theme
        cols = max(20, self.width())
        left = sum(1 for i in items if i.get("state") != "done")
        tally = f"{len(items) - left + 1} of {len(items)}"

        def row(mark: str, text: str, right: str, lead: str):
            room = cols - _vlen(lead) - _vlen(mark) - _vlen(right) - 3
            body = _fit(text, max(0, room))
            pad = " " * max(1, room - _vlen(body) + 1)
            return [
                ("class:plan.mark", f"{lead}{mark} "),
                ("class:plan", body),
                ("class:plan.dim", f"{pad}{right}"),
            ]

        out: list[tuple[str, str]] = []
        if goal:
            text, age = goal
            room = cols - _vlen(age) - 4
            body = _fit(text, max(0, room))
            pad = " " * max(1, room - _vlen(body) + 1)
            out += [
                ("class:plan.mark", f"{t.tool_glyph} "),
                ("class:plan", body),
                ("class:plan.dim", f"{pad}{age}"),
            ]
            if items:
                out.append(("", "\n"))
        if not items:
            return out

        if not self._plan_open:
            here = next(
                (i for i in items if i.get("state") == "doing"),
                next((i for i in items if i.get("state") != "done"), items[0]),
            )
            return out + row(
                _MARK[here.get("state", "pending")],
                here["text"],
                f"{tally}  ^T all",
                here.get("lead", ""),
            )

        shown = items[: self.PLAN_ROWS]
        for n, i in enumerate(shown):
            last = n == len(shown) - 1
            hidden = len(items) - len(shown)
            right = f"{tally}  ^T one" if last else ""
            if last and hidden:
                right = f"+{hidden} more  {right}"
            out += row(
                _MARK[i.get("state", "pending")],
                i["text"],
                right,
                i.get("lead", ""),
            )
            if not last:
                out.append(("", "\n"))
        return out

    ASK_DESC_LINES = 1

    # Rows the question text may take before it is cut.
    ASK_Q_ROWS = 4

    def _ask_label(self) -> str:
        """`question 2 of 3 · Surfaces`, `question · Storage`, `review`."""
        qs = self._ask_questions()
        if self._ask_reviewing():
            return "review"
        q = self._ask_now()
        topic = (q.header if q is not None else "") or ""
        if len(qs) > 1:
            head = f"question {self._ask_at + 1} of {len(qs)}"
        else:
            head = "question"
        return f"{head} · {topic}" if topic else head

    def _ask_questions(self) -> list:
        return self._ask or []

    def _ask_now(self):
        """The question on screen, or None when reviewing."""
        qs = self._ask_questions()
        if not qs:
            return None
        if 0 <= self._ask_at < len(qs):
            return qs[self._ask_at]
        return None if self._ask_reviewing() else qs[0]

    def _ask_reviewing(self) -> bool:
        qs = self._ask_questions()
        return bool(qs) and len(qs) > 1 and self._ask_at >= len(qs)

    def _ask_answers(self) -> list[tuple[list[str], str]]:
        """Every tab's answer, with the live one folded back in."""
        from yvsai.core.ask import OTHER

        out: list[tuple[list[str], str]] = []
        for i, q in enumerate(self._ask_questions()):
            st = (
                {
                    "index": self._ask_index,
                    "picked": self._ask_picked,
                    "note": self._ask_buf.text,
                    "seen": True,
                }
                if i == self._ask_at
                else self._ask_saved[i]
            )
            if not st.get("seen"):
                # Never opened.
                out.append(([], ""))
                continue
            rows = q.rows()
            chosen = [
                rows[k].label
                for k in sorted(st["picked"])
                if k < len(rows) and rows[k].label != OTHER
            ]
            out.append((chosen, str(st["note"]).strip()))
        return out

    def _ask_height(self) -> int:
        """Exactly the rows the card draws."""
        if not self._ask:
            return 0
        desc, keys = self._ask_shape()
        return min(self._ask_rows(desc, keys), self._ask_budget())

    def _ask_budget(self) -> int:
        """Rows the card may take: the terminal less the composer, the rule,
        the status line and a little transcript."""
        return max(8, self.height() - 6)

    def _ask_rows(self, desc_rows: int, keys: int = 0) -> int:
        """The card's height with descriptions of up to `desc_rows` rows and
        `keys` rows of key line: the top rule, the tabs where there are several
        questions, the body, and the three windows under it."""
        qs = self._ask_questions()
        if not qs:
            return 0
        rows = 1 + (1 if len(qs) > 1 else 0)  # the top rule, the tabs
        rows += 2 + keys  # the write-in row, the key line, the floor
        if self._ask_reviewing():
            return rows + 2 + len(qs)  # what it is, a blank, a row each
        q = self._ask_now()
        if q is None:
            return 0
        rows += len(self._wrapped(q.question, self.ASK_Q_ROWS, indent=0))
        rows += 1  # a blank under the question
        indent = self._ask_indent(q)
        for opt in q.rows():
            rows += 1
            if desc_rows:
                rows += len(
                    self._wrapped(
                        _described(opt.description), desc_rows, indent=indent
                    )
                )
        return rows

    def _ask_shape(self) -> tuple[int, int]:
        """(description rows, key-line rows) for the room there is."""
        budget = self._ask_budget()
        if self._ask_reviewing():
            return 0, 1 if self._ask_rows(0, 1) <= budget else 0
        for desc, keys in ((2, 1), (2, 0), (1, 0), (0, 1), (0, 0)):
            if self._ask_rows(desc, keys) <= budget:
                return desc, keys
        return 0, 0

    def _ask_desc_rows(self) -> int:
        """How many rows each option's description may have now."""
        return self._ask_shape()[0]

    def _ask_keys_rows(self) -> int:
        """1 while the card has room for its key line, else 0."""
        return self._ask_shape()[1] if self._ask else 0

    def _ask_tail_rows(self) -> int:
        """The rows under the card's body, each a window of its own: the
        write-in, the key line where there is room for it, the floor."""
        return 2 + self._ask_keys_rows()

    @staticmethod
    def _ask_indent(q) -> int:
        """Where an option's label starts: past the pointer's two cells, and
        past `[✓] ` on a multi-select."""
        return 2 + (4 if q.multi else 0)

    def _wrapped(self, text: str, cap: int, indent: int = 1) -> list[str]:
        """`text` as up to `cap` rows for the card's inner width."""
        text = _flat(text)
        if not text or cap <= 0:
            return []
        room = max(8, self.width() - 4 - indent)
        out: list[str] = []
        line = ""
        for word in text.split():
            if not line:
                line = word
            elif _vlen(line) + 1 + _vlen(word) <= room:
                line += " " + word
            else:
                out.append(line)
                line = word
                if len(out) == cap:
                    break
        if len(out) < cap and line:
            out.append(line)
        if len(out) == cap:
            drawn = sum(len(x.split()) for x in out)
            if drawn < len(text.split()):
                out[-1] = _fit(out[-1], room - 2).rstrip() + " …"
        return [_fit(ln, room) for ln in out[:cap]]

    @staticmethod
    def _card_row(frags, inner: int) -> list[tuple[str, str]]:
        """`frags` inside the card's frame, padded to `inner` cells: the kit's
        row (`Dialog._framed`), with its line break."""
        used = sum(_vlen(t) for _s, t in frags)
        return [
            ("class:rule", "│ "),
            *frags,
            ("", " " * max(0, inner - used)),
            ("class:rule", " │"),
            ("", "\n"),
        ]

    def _ask_fragments(self):
        """The question card's body, in the picker kit's look."""
        if not self._ask:
            return []
        qs = self._ask_questions()
        cols = max(28, self.width())
        inner = cols - 4
        out: list[tuple[str, str]] = []

        def put(frags) -> None:
            out.extend(self._card_row(frags, inner))

        from yvsai.ui import dialog_look as L

        reviewing = self._ask_reviewing()
        if reviewing:
            sub = "Review"
        elif len(qs) > 1:
            sub = f"{self._ask_at + 1} of {len(qs)}"
        else:
            sub = qs[0].header or ""
        title = "Questions" if len(qs) > 1 else "Question"
        out += L.top_rule(title, sub, [], cols, rim=self._rim)
        out.append(("", "\n"))

        answers = self._ask_answers()
        if len(qs) > 1:
            # A chip a question, `✓` where it has an answer and `☐`
            # where it has none then Send, which is the review.
            names = [
                f"{'✓' if (chosen or note) else '☐'} {q.header or i + 1}"
                for i, (q, (chosen, note)) in enumerate(
                    zip(qs, answers, strict=True)
                )
            ]
            put(L.tab_row([*names, "Send"], self._ask_at, inner))

        if reviewing:
            put([("class:picker.fact", _fit("Your answers", inner))])
            put([])
            heads = [_flat(q.header or q.question) for q in qs]
            width = min(
                max((_vlen(h) for h in heads), default=0) + 2, inner // 2
            )
            for q, head, (chosen, note) in zip(
                qs, heads, answers, strict=True
            ):
                label = _fit(head, max(1, width - 2))
                said: list[tuple[str, str]] = [
                    (
                        "class:picker.label",
                        label + " " * (width - _vlen(label)),
                    )
                ]
                if q.kind == "text":
                    said.append(
                        ("class:picker.value", _flat(note))
                        if note
                        else ("class:picker.desc", "Not answered")
                    )
                else:
                    if chosen:
                        said.append(
                            (
                                "class:picker.value",
                                "; ".join(_said(c) for c in chosen),
                            )
                        )
                    else:
                        said.append(("class:picker.desc", "Not answered"))
                    if note:
                        said.append(
                            ("class:picker.desc", f"  ({_flat(note)})")
                        )
                put(_crop_frags(said, inner))
            return out

        q = self._ask_now()
        for ln in self._wrapped(q.question, self.ASK_Q_ROWS, indent=0):
            put([("class:picker.fact", ln)])
        put([])
        desc_rows = self._ask_desc_rows()
        indent = self._ask_indent(q)
        for i, opt in enumerate(q.rows()):
            here = i == self._ask_index
            cls = "class:picker.label.on" if here else "class:picker.label"
            # The pointer is the highlight under NO_COLOR, where
            # the accent is gone
            frags: list[tuple[str, str]] = [
                ("class:picker.ptr", "❯ ") if here else ("", "  ")
            ]
            if q.multi:
                # A box only where several may be ticked: a
                # radio drawn as a checkbox is what radio
                # buttons exist to avoid.
                frags.append(
                    (cls, "[✓] " if i in self._ask_picked else "[ ] ")
                )
            tail = (
                "   suggested"
                if opt.suggested and "recommended" not in opt.label.lower()
                else ""
            )
            room = max(1, inner - indent - _vlen(tail))
            frags.append((cls, _fit(_said(opt.label), room)))
            if tail:
                frags.append(("class:picker.desc", tail))
            put(frags)
            for ln in self._wrapped(
                _described(opt.description), desc_rows, indent=indent
            ):
                put([("", " " * indent), ("class:picker.desc", ln)])

        # The write-in row, the key line and the floor are windows of
        # their own under this one
        return out

    def _ask_placeholder(self) -> str:
        """What the empty write-in says typing does, the kit's field rule: a
        note on an answer, the answer itself in place of the list, or the
        answer to a question that has no list."""
        from yvsai.core.ask import OTHER

        if not self._ask or self._ask_buf.text or self._ask_reviewing():
            return ""
        q = self._ask_now()
        if q is None:
            return ""
        if q.kind == "text":
            return "Type your answer"
        rows = q.rows()
        if (
            0 <= self._ask_index < len(rows)
            and rows[self._ask_index].label == OTHER
        ):
            return "Type what you want instead"
        return "Type to add a note"

    def _ask_writein_lead(self) -> list[tuple[str, str]]:
        """`│ ❯ `: the frame's edge and the prompt."""
        q = self._ask_now()
        here = q is not None and q.kind == "text"
        return [
            ("class:rule", "│ "),
            ("class:picker.ptr" if here else "class:picker.desc", "❯ "),
        ]

    def _ask_writein_fragments(self):
        """The write-in row as one line, for the tests and the re-bake: `│ ❯
        what was typed │`."""
        cols = max(28, self.width())
        inner = cols - 6
        typed = _fit(self._ask_buf.text, inner)
        said = (
            ("class:picker.label", typed)
            if typed
            else ("class:picker.desc", _fit(self._ask_placeholder(), inner))
        )
        return [
            *self._ask_writein_lead(),
            said,
            ("", " " * max(0, inner - _vlen(said[1]))),
            ("class:rule", " │"),
        ]

    def _ask_keys_fragments(self):
        """The card's key line inside its frame, in the kit's words and style."""
        from yvsai.ui import dialog_look as L

        cols = max(28, self.width())
        inner = cols - 4
        line = L.key_line(self._card_keys(), inner, short=self.CARD_SHORT)
        return self._card_row([("class:picker.keys", line)], inner)[:-1]

    def _ask_floor_fragments(self):
        cols = max(28, self.width())
        return [("class:card.shade", "└" + "─" * (cols - 2) + "┘")]

    # The one word a card's key phrase shortens to where the line is
    # narrow.
    CARD_SHORT = {
        "to keep it": "keep",
        "for the next question": "next",
        "to send all": "send",
    }

    def _card_keys(self) -> list[tuple[str, str]]:
        """What each key does on the card in front of you, as (key, words)."""
        if self._appr is not None:
            out = [
                ("Esc", "to stop" if self.busy else "to cancel"),
                ("←/→", "to choose"),
                ("Enter", "to confirm"),
            ]
            _shown, above, below = self._appr_window(max(24, self.width()) - 4)
            if above or below:
                out.append(("↑/↓", "to scroll"))
            if self._appr_letters_answer():
                out.append(
                    (" ".join(k for k, _c in self.APPR_KEYS), "to answer")
                )
            return out
        if self._ask is None:
            return []
        if self.dialog.owns_card():
            # Escape on a dialog's own confirm keeps the setting
            # and leaves the turn running, so "skip and stop" would
            # be false.
            esc = "to keep it"
        else:
            # With a turn running Esc stops it, the questions going
            # unanswered with it; with none it leaves them
            # unanswered.
            esc = "to stop" if self.busy else "to skip"
        out = [("Esc", esc)]
        qs = self._ask_questions()
        q = self._ask_now()
        if q is not None and q.rows():
            out.append(("↑/↓", "to choose"))
        if len(qs) > 1:
            out.append(("←/→", "to switch"))
        if q is not None and q.multi:
            out.append(("Space", "to tick"))
        if self._ask_reviewing():
            out.append(("Enter", "to send all"))
        elif len(qs) > 1:
            out.append(("Enter", "for the next question"))
        else:
            out.append(("Enter", "to send"))
        return out

    def _appr_rows(self, inner: int) -> list[str]:
        """The command as rows that FIT, every one of them."""
        a = self._appr or {}
        width = max(1, inner)
        # Kept on the card for its width, as the diff below is: "a
        # command is short" stopped being true with a feedback report,
        # whose card is the whole report
        view = a.get("preview")
        raw = a.get("command", "")
        kept = a.get("_rows")
        if kept and kept[0] == width and kept[1] is raw and kept[2] is view:
            return kept[3]
        out: list = []
        command = str(raw)
        if view:
            count = f"+{int(view.get('adds', 0))} −{int(view.get('dels', 0))}"
            lines = command.splitlines() or [""]
            lines[-1] = f"{lines[-1]}  {count}" if lines[-1] else count
            command = "\n".join(lines)
        for ln in command.splitlines() or [""]:
            if not ln:
                out.append("")
                continue
            out.extend(_soft_chunks(ln, width))
        if view:
            out.extend(self._appr_diff(view, width))
        if self._appr is not None:
            a["_rows"] = (width, raw, view, out)
        return out

    def _appr_diff(self, view: dict, width: int) -> list:
        """The diff's rows at `width`, kept on the card for that width."""
        a = self._appr or {}
        kept = a.get("_diff")
        if kept and kept[0] == width and kept[2] is view:
            return kept[1]
        from yvsai.ui import diffview
        from yvsai.ui import render as _render

        try:
            rows: list = list(diffview.fragments(view, self.theme, width))
        except Exception:  # noqa: BLE001
            rows = []
        note = _render._cut_note(view, len(view.get("lines") or []))
        if note:
            rows.append(note)
        a["_diff"] = (width, rows, view)
        return rows

    def _appr_window(self, inner: int) -> tuple[list, int, int]:
        """(rows on screen, hidden above, hidden below) for the card."""
        rows = self._appr_rows(max(1, inner - 2))
        n = self._appr_shape(inner)["cmd"]
        top = max(0, len(rows) - n)
        off = max(0, min(self._appr_off, top))
        shown = rows[off : off + n]
        return shown, off, max(0, len(rows) - off - len(shown))

    def _appr_scroll(self, n: int) -> None:
        """Move the command window."""
        self._appr_off = max(0, self._appr_off + n)
        self.invalidate()

    def _appr_shape(self, inner: int) -> dict:
        """What the approval card draws in the room it has."""
        a = self._appr or {}
        total = len(self._appr_rows(max(1, inner - 2))) or 1
        desc = 1 if self._appr_reason() else 0
        said = 1 if a.get("reason") else 0
        fixed = (
            2  # the top rule and the floor
            + len(self._appr_asker_rows(inner))
            + len(self._appr_choice_rows(inner))
        )
        budget = self._ask_budget()
        rungs = (
            (3, desc, said, 1, 1, 1),
            (3, desc, said, 1, 1, 0),
            (3, desc, said, 1, 0, 0),
            (3, desc, said, 0, 0, 0),
            (3, 0, said, 0, 0, 0),
            (1, 0, said, 0, 0, 0),
            (1, 0, 0, 0, 0, 0),
        )
        for least, d, s, blank, keys, air in rungs:
            room = budget - fixed - d - s - blank - keys - air
            if total <= min(room, self.APPR_CMD_LINES):
                cmd, marker = total, 0
            else:
                cmd, marker = min(self.APPR_CMD_LINES, room - 1), 1
                if cmd < min(least, total):
                    continue
            break
        else:
            d = s = blank = keys = air = 0
            cmd, marker = 1, int(total > 1)
        rows = fixed + cmd + marker + d + s + blank + keys + air
        return dict(
            cmd=cmd,
            marker=marker,
            desc=d,
            said=s,
            blank=blank,
            keys=keys,
            air=air,
            rows=rows,
        )

    def _approval_height(self) -> int:
        """Exactly the rows the card needs."""
        if not self._appr:
            return 0
        return self._appr_shape(max(24, self.width()) - 4)["rows"]

    def _appr_reason(self) -> str:
        """The description, unless it is only restating the command."""
        a = self._appr or {}
        why = str(a.get("description", "")).strip()
        cmd = str(a.get("command", "")).strip()
        return "" if not why or why in cmd or cmd in why else why

    def _appr_asker_rows(self, inner: int) -> list[str]:
        """`Asked by agent 4f9c1a`, on rows of its own and never cut."""
        who = _flat((self._appr or {}).get("asker") or "")
        if not who:
            return []
        out: list[str] = []
        line = ""
        for word in f"Asked by {who}".split():
            pieces = _chunks(word, inner) if _vlen(word) > inner else [word]
            for piece in pieces:
                if not line:
                    line = piece
                elif _vlen(line) + 1 + _vlen(piece) <= inner:
                    line += " " + piece
                else:
                    out.append(line)
                    line = piece
        if line:
            out.append(line)
        return out

    def _appr_letters_answer(self) -> bool:
        """The letters answer the card only with nothing typed."""
        return (
            self._appr is not None
            and not self.input.buffer.text
            and not self.find.focused()
            and not self.dialog.holds()
        )

    def _appr_choice_rows(self, inner: int) -> list[list[tuple[str, str]]]:
        """The five answers as rows that fit, every letter on the card."""
        letter = {c: k for k, c in self.APPR_KEYS}
        own = (self._appr or {}).get("labels") or {}
        groups: list[list[tuple[str, str]]] = []
        for i, c in enumerate(self.APPR_CHOICES):
            label = _capital(_flat(own.get(c) or self.APPR_LABELS.get(c, c)))
            label = _ell(label, max(1, inner - 4))
            sel = i == self._appr_index
            groups.append(
                [
                    ("class:picker.ptr", "❯ ") if sel else ("", "  "),
                    (
                        "class:picker.ptr" if sel else "class:picker.desc",
                        f"{letter.get(c, ' ')} ",
                    ),
                    (
                        "class:picker.label.on"
                        if sel
                        else "class:picker.label",
                        label,
                    ),
                ]
            )
        # Two cells between answers, so the pointer never sits on the
        # answer before it: `call ❯ d Deny`, not `call ❯ d Deny`.
        gap = ("", "  ")
        rows: list[list[tuple[str, str]]] = [[]]
        for g in groups:
            cells = sum(_vlen(t) for _c, t in g)
            here = sum(_vlen(t) for _c, t in rows[-1])
            need = cells + (_vlen(gap[1]) if rows[-1] else 0)
            if rows[-1] and here + need > inner:
                rows.append([])
            if rows[-1]:
                rows[-1].append(gap)
            rows[-1].extend(g)
        return rows

    def _approval_fragments(self):
        """The approval card, in the picker kit's look."""
        a = self._appr
        if not a:
            return []
        from yvsai.ui import dialog_look as L

        cols = max(24, self.width())
        inner = cols - 4
        shape = self._appr_shape(inner)

        def put(frags) -> None:
            out.extend(self._card_row(frags, inner))

        out: list[tuple[str, str]] = list(
            L.top_rule("Approval", "", [], cols, rim=self._rim)
        )
        out.append(("", "\n"))
        for ln in self._appr_asker_rows(inner):
            put([("class:status.warn", ln)])
        shown, above, below = self._appr_window(inner)
        for ln in shown or [""]:
            if isinstance(ln, list):  # a diff row, fragments already
                put([("", "  "), *ln])
            else:
                put([("", "  "), ("class:picker.value", ln)])
        if above or below:
            # Never a silent cut. The marker says how much is off
            # screen in each direction, and it is a row of the card
            # so it cannot itself be cropped away.
            bits = []
            if above:
                bits.append(f"↑ {above} more line{'' if above == 1 else 's'}")
            if below:
                bits.append(f"↓ {below} more line{'' if below == 1 else 's'}")
            if not shape["keys"]:
                bits.append("·  ↑↓ scroll")
            put(
                [
                    ("", "  "),
                    ("class:status.warn", _fit("  ".join(bits), inner - 2)),
                ]
            )
        if shape["desc"]:
            put(
                [
                    ("", "  "),
                    (
                        "class:picker.desc",
                        _ell(_flat(self._appr_reason()), inner - 2),
                    ),
                ]
            )
        if shape["said"]:
            said = _flat(a.get("reason"))
            put(
                [
                    ("", "  "),
                    (
                        "class:picker.desc",
                        _ell(f"model's reason: {said}", inner - 2),
                    ),
                ]
            )
        if shape["blank"]:
            put([])
        for choices in self._appr_choice_rows(inner):
            put(choices)
        if shape["keys"]:
            line = L.key_line(self._card_keys(), inner, short=self.CARD_SHORT)
            put([("class:picker.keys", line)])
        out.append(("class:card.shade", "└" + "─" * (cols - 2) + "┘"))
        if shape["air"]:
            # A row of air.
            out += [("", "\n"), ("", "")]
        return out

    def _slot(self, name: str, split):
        """A slot of the layout: what is in `self.slots[name]`, stacked by
        `split`, read as the frame is drawn."""

        def _stack():
            # A lone surface stands as itself, so its own Dimension
            # reaches the divider.
            items = list(self.slots[name])
            return items[0] if len(items) == 1 else split(items)

        return ConditionalContainer(
            DynamicContainer(_stack),
            filter=Condition(lambda: bool(self.slots[name])),
        )

    def _layout(self) -> HSplit:
        # One bar per row of the composer, not one bar.
        full = HSplit(
            [
                # The transcript takes all free space; a view
                # in `over` stands in for it, and `side` sits
                # to its right.
                VSplit(
                    [
                        DynamicContainer(
                            lambda: (
                                self.slots["over"][-1]
                                if self.slots["over"]
                                else self.body
                            )
                        ),
                        self._slot("side", VSplit),
                    ]
                ),
                self._slot("under", HSplit),
                ConditionalContainer(
                    HSplit(
                        [
                            Window(
                                height=D.exact(1),
                                content=FormattedTextControl(
                                    self._secret_fragments
                                ),
                                style="class:appr",
                            ),
                            Window(
                                height=D.exact(1),
                                content=self._secret_control,
                                style="class:appr",
                            ),
                            Window(
                                height=D.exact(1),
                                content=FormattedTextControl(
                                    self._secret_hint
                                ),
                                style="class:appr",
                            ),
                        ]
                    ),
                    filter=Condition(lambda: self._secret is not None),
                ),
                ConditionalContainer(
                    HSplit(
                        [
                            Window(
                                height=lambda: D.exact(
                                    max(
                                        1,
                                        self._ask_height()
                                        - self._ask_tail_rows(),
                                    )
                                ),
                                content=FormattedTextControl(
                                    self._ask_fragments
                                ),
                                style="class:appr",
                            ),
                            # The write-in row,
                            # INSIDE the frame. The
                            # note field is a real
                            # buffer rather than
                            # accumulated
                            # keypresses, for the
                            # reason the secret
                            # prompt is.
                            VSplit(
                                [
                                    Window(
                                        width=D.exact(4),
                                        content=FormattedTextControl(
                                            self._ask_writein_lead
                                        ),
                                        style="class:appr",
                                    ),
                                    Window(
                                        content=self._ask_control,
                                        style="class:appr",
                                    ),
                                    Window(
                                        width=D.exact(2),
                                        content=FormattedTextControl(
                                            lambda: [("class:rule", " │")]
                                        ),
                                        style="class:appr",
                                    ),
                                ],
                                height=D.exact(1),
                            ),
                            # The card's key line,
                            # the first thing a
                            # short window gives up
                            # (`_ask_shape`): the
                            # status line says the
                            # same words.
                            ConditionalContainer(
                                Window(
                                    height=D.exact(1),
                                    content=FormattedTextControl(
                                        self._ask_keys_fragments
                                    ),
                                    style="class:appr",
                                ),
                                filter=Condition(
                                    lambda: self._ask_keys_rows() > 0
                                ),
                            ),
                            Window(
                                height=D.exact(1),
                                content=FormattedTextControl(
                                    self._ask_floor_fragments
                                ),
                                style="class:appr",
                            ),
                        ]
                    ),
                    filter=Condition(lambda: self._ask is not None),
                ),
                ConditionalContainer(
                    Window(
                        height=lambda: D.exact(self._approval_height()),
                        content=FormattedTextControl(self._approval_fragments),
                        style="class:appr",
                    ),
                    filter=Condition(lambda: self._appr is not None),
                ),
                # The palette, in the same slot and for the
                # same reason.
                ConditionalContainer(
                    Window(
                        height=lambda: D.exact(self._aside_height()),
                        content=FormattedTextControl(self._aside_fragments),
                        style="class:appr",
                    ),
                    filter=Condition(lambda: self._aside is not None),
                ),
                ConditionalContainer(
                    Window(
                        height=lambda: D.exact(self._help_height()),
                        content=FormattedTextControl(self._help_fragments),
                        style="class:appr",
                    ),
                    filter=Condition(lambda: self._help),
                ),
                ConditionalContainer(
                    Window(
                        height=lambda: D.exact(self._palette_height()),
                        content=FormattedTextControl(self._palette_fragments),
                        style="class:appr",
                    ),
                    filter=Condition(self._palette_open),
                ),
                # Menu sits above the composer: the composer is
                # the last thing on screen, so a dropdown below
                # it would render off the bottom.
                ConditionalContainer(
                    CompletionsMenu(max_height=12, scroll_offset=1),
                    filter=Condition(
                        lambda: (
                            self.input.buffer.complete_state is not None
                            and not self._palette_open()
                        )
                    ),
                ),
                # The spinner is no longer a row of its own: it
                # folds into the opening rule below
                # (self._rule(top=True)), which is drawn every
                # frame anyway.
                ConditionalContainer(
                    Window(
                        height=lambda: D.exact(self._plan_height()),
                        content=FormattedTextControl(self._plan_fragments),
                        style="class:plan",
                    ),
                    filter=Condition(lambda: self._plan_height() > 0),
                ),
                ConditionalContainer(
                    Window(
                        height=lambda: D.exact(self._queue_height()),
                        content=FormattedTextControl(self._queue_fragments),
                        style="class:plan",
                    ),
                    filter=Condition(lambda: self._queue_height() > 0),
                ),
                self._slot("bar", HSplit),
                self._rule(top=True),
                VSplit(
                    # No side edges.
                    [self.input],
                    height=lambda: D.exact(self._composer_rows()),
                ),
                self._rule(top=False),
                Window(
                    height=D.exact(1),
                    content=FormattedTextControl(self._status_line),
                    style="class:status",
                ),
            ]
        )
        # The list itself, not a copy: FloatContainer reads it each
        # frame, so a float put there later is drawn without rebuilding
        # anything.
        full = FloatContainer(content=full, floats=self.floats)
        return HSplit(
            [
                ConditionalContainer(
                    full, filter=Condition(lambda: not self._too_small())
                ),
                ConditionalContainer(
                    Window(
                        content=FormattedTextControl(
                            self._too_small_fragments
                        ),
                        style="class:appr",
                    ),
                    filter=Condition(self._too_small),
                ),
            ],
            style="class:ground",
        )

    def width(self) -> int:
        try:
            return self.app.output.get_size().columns
        except Exception:  # noqa: BLE001
            import shutil

            return shutil.get_terminal_size((80, 24)).columns

    def body_width(self) -> int:
        """The transcript's columns: the terminal less the side slot."""
        cols = self.width()
        used = 0
        for c in list(self.slots.get("side") or ()):
            try:
                from prompt_toolkit.layout.containers import to_container

                used += int(to_container(c).preferred_width(cols).preferred)
            except Exception:  # noqa: BLE001
                pass
        return max(1, cols - used)

    def height(self) -> int:
        try:
            return self.app.output.get_size().rows
        except Exception:  # noqa: BLE001
            return 24

    # -- keys -------------------------------------------------------------

    def _mouse_keys(self) -> KeyBindings:
        """Every mouse report, wherever it lands (`_mouse_report`)."""
        kb = KeyBindings()

        @kb.add(Keys.Vt100MouseEvent)
        def _(event):
            return self._mouse_report(event)

        return kb

    def _keys(self) -> KeyBindings:
        kb = KeyBindings()
        asking = Condition(lambda: self._secret is not None)

        @kb.add("enter", filter=asking, eager=True)
        def _(event):
            self._on_secret_enter()

        @kb.add("escape", filter=asking, eager=True)
        def _(event):
            self._resolve_secret(CANCELLED)

        @kb.add("c-c", filter=asking, eager=True)
        def _(event):
            self._resolve_secret(CANCELLED)

        asking_q = Condition(lambda: self._ask is not None)

        @kb.add("up", filter=asking_q, eager=True)
        def _(event):
            self._ask_move(-1)

        @kb.add("down", filter=asking_q, eager=True)
        def _(event):
            self._ask_move(1)

        @kb.add(" ", filter=asking_q, eager=True)
        def _(event):
            # Only where several answers make sense.
            here = self._ask_now()
            if here is not None and here.multi:
                self._ask_toggle()
            else:
                event.current_buffer.insert_text(" ")

        @kb.add("enter", filter=asking_q, eager=True)
        def _(event):
            self._ask_confirm()

        @kb.add("left", filter=asking_q, eager=True)
        def _(event):
            self._ask_tab(-1)

        @kb.add("right", filter=asking_q, eager=True)
        def _(event):
            self._ask_tab(1)

        pending = Condition(lambda: self._appr is not None)

        @kb.add("left", filter=pending, eager=True)
        def _(event):
            self._appr_index = (self._appr_index - 1) % len(self.APPR_CHOICES)
            self.invalidate()

        @kb.add("right", filter=pending, eager=True)
        def _(event):
            self._appr_index = (self._appr_index + 1) % len(self.APPR_CHOICES)
            self.invalidate()

        @kb.add("up", filter=pending, eager=True)
        def _(event):
            self._appr_scroll(-1)

        @kb.add("down", filter=pending, eager=True)
        def _(event):
            self._appr_scroll(1)

        @kb.add("enter", filter=pending, eager=True)
        def _(event):
            self._resolve_approval(self.APPR_CHOICES[self._appr_index])

        @kb.add("escape", filter=pending, eager=True)
        def _(event):
            self._resolve_approval("deny")

        # A letter answers only with nothing typed.
        pending_quiet = Condition(self._appr_letters_answer)
        for _k, _c in self.APPR_KEYS:

            @kb.add(_k, filter=pending_quiet, eager=True)
            def _(event, _choice=_c):
                self._resolve_approval(_choice)

        @kb.add("enter")
        def _(event):
            # Dispatch on state, in one handler, in the order a
            # user expects: answer what is in front of you before
            # sending what is behind it.
            if self._aside_pick():
                return
            b = event.current_buffer
            if self._voice_retry(b):
                return
            cs = b.complete_state
            if cs and cs.completions:
                idx = cs.complete_index
                # An explicit arrow-key selection wins;
                # otherwise take the best match, which the
                # completer already ranked first.
                pick = None
                if idx is not None and 0 <= idx < len(cs.completions):
                    pick = cs.completions[idx]
                elif idx is None:
                    pick = cs.completions[0]
                if pick is not None:
                    before = b.text
                    b.complete_state = None  # clear BEFORE mutating text
                    b.apply_completion(pick)
                    if b.text != before:
                        return
                else:
                    b.complete_state = None  # stale index: just drop it
            self._submit_text(b)

        @kb.add("escape", "enter")
        def _(event):
            event.current_buffer.insert_text("\n")

        @kb.add("s-tab")
        def _(event):
            """Cycle permission mode, at once."""
            if self._appr is not None or self._secret is not None:
                return
            if self.on_mode_cycle:
                self.on_mode_cycle()

        @kb.add("tab")
        def _(event):
            b = event.current_buffer
            if self._column_tab():
                # K3: Tab on an empty composer goes into the
                # side column.
                self.side.focus()
                return
            if b.complete_state:
                c = b.complete_state.current_completion
                if c is None:
                    b.go_to_completion(0)
                    c = (
                        b.complete_state
                        and b.complete_state.current_completion
                    )
                if c is not None:
                    b.apply_completion(c)
            else:
                b.start_completion()

        @kb.add("escape", eager=True)
        def _(event):
            # The shell's rung, which would come first, is not here
            if self._secret is not None:
                own = self.dialog.owns_secret()
                self._resolve_secret(CANCELLED)
                if not own:
                    self._stop_the_turn()
                return
            # An approval and a question can be up TOGETHER.
            if self._appr is None and self.dialog.owns_card():
                # A safety row's confirm is the user's own
                # card, raised from a dialog they opened, and
                # nothing the model is doing waits on it
                self.dialog.keep_card()
                return
            if self._appr is not None or self._ask is not None:
                if self._appr is not None:
                    # UNANSWERED, never "deny".
                    from yvsai.tools.permissions import UNANSWERED

                    self._resolve_approval(UNANSWERED)
                if self._ask is not None:
                    # Skipped, not answered: every question
                    # of it. format_answers() says so in as
                    # many words, so the model cannot read
                    # silence as agreement.
                    self._resolve_ask([([], "") for _ in self._ask])
                self._stop_the_turn()
                return
            if self.voice is not None and self.voice.active:
                # A recording, or one being heard, is thrown
                # away and nothing is written: a view's rung,
                # so a running turn runs on
                self.voice.cancel()
                return
            if self.dialog.is_open:
                # A view that holds the keyboard, like the bar
                # below: back one level and the turn runs on.
                self.dialog.escape()
                return
            if self.find.is_open:
                # The first view: the bar holds the keyboard,
                # so the key goes to what you are typing into.
                # The turn runs on.
                self.find.close()
                return
            if self._aside is not None:
                # A view, so the old rung stands: the panel
                # closes and the turn is left alone.
                self._aside = None
                self.invalidate()
                return
            if self._help:
                self._help = False
                self.invalidate()
                return
            if self._palette_open():
                # Hide the list. A bare command word is cleared
                # with it.
                b = self.input.buffer
                if " " not in b.text.strip():
                    b.reset()
                else:
                    self._palette.dismissed = True
                self.invalidate()
                return
            if (view := self._over_view()) is not None:
                # A view: out of a conversation, then off the
                # screen, and the turn behind it left alone
                # (`ui/board.py`).
                view.escape()
                return
            if self._column_has_keys():
                # The side column steps out of a watch view,
                # then gives the keyboard back; a view's rung,
                # so a turn running behind it runs on.
                self.side.back()
                return
            if self._selection_live():
                self.selection.clear()
                self.invalidate()
                return
            if self._toast_standing():
                # A peer's message standing in the corner, with
                # nothing running: it goes.
                self.toasts.dismiss()
                return
            if self.busy and self.on_interrupt:
                self.on_interrupt()
                return
            # Shell mode with nothing written after its mark: the
            # press leaves the mode, as Backspace would, and acts
            mark = self._shell_mark()
            if mark and event.current_buffer.text == mark:
                event.current_buffer.reset()
                return
            if event.current_buffer.text:
                return
            now = _time.monotonic()
            if 0 < now - self._esc_at <= DOUBLE_ESC:
                self._esc_at = 0.0
                # The prompts you sent, newest first, in the
                # dialog bare `/rewind` opens
                # (`ui/rewind_pick.py`).
                rewind_pick.open(self)
            else:
                self._esc_at = now

        @kb.add("c-\\")
        def _(event):
            # The side column, shown or hidden; shown is the
            # width's own. To the transcript that is a resize, and
            # the next frame re-bakes for it.
            if self.side is not None:
                self.side.toggle(self.width())

        @kb.add("c-g")
        def _(event):
            # Answer the peer's message standing in the corner.
            # Nothing standing, nothing.
            if self.toasts is not None and self.corner_free():
                self.toasts.reply(self.input.buffer)

        @kb.add("c-b")
        def _(event):
            # Stop waiting without killing it.
            if self.busy and self.on_background:
                self.on_background()

        @kb.add("c-c")
        def _(event):
            # Same shadowing as Escape above, and the same remedy.
            # A modal is answered before anything else looks at the
            # buffer.
            if self._secret is not None:
                self._resolve_secret(CANCELLED)
                return
            # A selection first, a card's included: the terminal's
            # own copy key given back.
            if self._selection_live():
                self.copy_selection()
                self.selection.clear()
                self.invalidate()
                return
            buf = self.input.buffer
            if buf.selection_state is not None:
                # A drag in the composer is prompt_toolkit's
                # own selection
                data = buf.copy_selection()
                if data.text:
                    self._copy_text(data.text)
                self.invalidate()
                return
            # The approval before the question: with both cards up
            # it is the one the keys reach and the footer names,
            # and this ladder asked the question first.
            if self._appr is not None:
                self._resolve_approval("deny")
                return
            if self._ask is not None:
                # Skipped, not answered: every question of it.
                # format_ answers() says so in as many words,
                # so the model cannot read silence as
                # agreement.
                self._resolve_ask([([], "") for _ in self._ask])
                return
            if self.dialog.is_open:
                # Escape's rung: with an empty filter this
                # quit.
                self.dialog.escape()
                return
            if self.find.is_open:
                # Escape's rung, here too: an empty query on an
                # idle session would otherwise have quit the
                # program.
                self.find.close()
                return
            # The same rungs Escape has, in the same order: a
            # panel, the ? overlay and the palette are closed
            # before anything looks at the buffer.
            if self._aside is not None:
                self._aside = None
                self.invalidate()
                return
            if self._help:
                self._help = False
                self.invalidate()
                return
            if self._palette_open():
                b = self.input.buffer
                if " " not in b.text.strip():
                    b.reset()
                else:
                    self._palette.dismissed = True
                self.invalidate()
                return
            if (view := self._over_view()) is not None:
                # Escape's rung: with nothing typed this quit
                # the program.
                view.escape()
                return
            if self._column_has_keys():
                # Escape's rung for the side column, before the
                # line is cleared or the program quits.
                self.side.back()
                return
            if self._toast_standing():
                self.toasts.dismiss()
                return
            if event.current_buffer.text:
                event.current_buffer.reset()
            elif self.busy and self.on_interrupt:
                self.on_interrupt()
            else:
                event.app.exit()

        @kb.add("c-d")
        def _(event):
            # Not from the find bar, whose buffer is empty more
            # often than the composer's.
            if self.find.focused():
                return
            if not event.current_buffer.text:
                event.app.exit()

        empty = Condition(
            lambda: (
                not self.input.buffer.text
                and self._ask is None
                and self._appr is None
                and not self.find.focused()
            )
        )

        @kb.add("up", filter=empty, eager=True)
        def _(event):
            # A failed transcription first: its sentence stands
            # where the prompt is and says ↑.
            if self._voice_retry(event.current_buffer):
                return
            # What is queued comes back to edit first: the block
            # above says `↑ to edit`, and Enter queues it again.
            if self._queue_view() and self.on_unqueue is not None:
                back = self.on_unqueue()
                if back:
                    short = pastes.collapse(back)
                    event.current_buffer.document = Document(short, len(short))
                    self.invalidate()
                    return
            # With text in the box, Up means history. With an empty
            # box there is no history intent.
            self._follow = False
            self.body.vertical_scroll = max(0, self.body.vertical_scroll - 2)

        @kb.add("down", filter=empty, eager=True)
        def _(event):
            # Past the bottom is where the jobs are.
            if self._follow or self.body.vertical_scroll >= self._max_scroll():
                if self._open_jobs():
                    return
            self.body.vertical_scroll += 2
            if self.body.vertical_scroll >= self._max_scroll():
                self._follow = True

        not_secret = Condition(lambda: self._secret is None)

        voicing = Condition(
            lambda: (
                self.voice is not None
                and self._ask is None
                and self._appr is None
                and self._secret is None
                and not self.dialog.is_open
                and not self.find.focused()
                and self.app.layout.has_focus(self.input.buffer)
                and self.voice.listening()
            )
        )

        @kb.add(" ", filter=voicing, eager=True)
        def _(event):
            self.voice.space(event.current_buffer)

        @kb.add("?", filter=empty & not_secret, eager=True)
        def _(event):
            """Help, but only with nothing typed."""
            self._help = not self._help
            self.invalidate()

        @kb.add("c-p")
        def _(event):
            """The parameters."""
            if self._appr is not None or self._secret is not None:
                return
            if self.on_submit:
                self.on_submit("/params")

        palette_up = Condition(
            lambda: self._palette_open() and self._ask is None
        )

        @kb.add("up", filter=palette_up, eager=True)
        def _(event):
            self._palette.move(-1, len(self._palette_sync()))
            self.invalidate()

        @kb.add("down", filter=palette_up, eager=True)
        def _(event):
            self._palette.move(1, len(self._palette_sync()))
            self.invalidate()

        aside_up = Condition(
            lambda: self._aside is not None and self._ask is None
        )

        # Arrows, not j/k.
        @kb.add("up", filter=aside_up, eager=True)
        def _(event):
            self._aside_scroll(-1)

        @kb.add("down", filter=aside_up, eager=True)
        def _(event):
            self._aside_scroll(1)

        # Only when there is something to switch.
        aside_tabs = Condition(
            lambda: (
                self._aside is not None
                and self._ask is None
                and len(self._aside.get("tabs") or ()) > 1
            )
        )

        @kb.add("left", filter=aside_tabs, eager=True)
        def _(event):
            self._aside_tab(-1)

        @kb.add("right", filter=aside_tabs, eager=True)
        def _(event):
            self._aside_tab(1)

        @kb.add("enter", filter=palette_up, eager=True)
        def _(event):
            """Enter with the palette up."""
            b = event.current_buffer
            # The completer thread keeps filling this even with the
            # menu suppressed, and a stale index is what crashes
            # CompletionState the next time one opens.
            b.complete_state = None

            rows = self._palette_sync()
            word, _arg, spaced = self._palette.parse(b.text)

            if not rows:
                # No opinion: the line goes through exactly as
                # typed.
                self._submit_text(b)
                return

            if spaced and rows[0].prompt:
                # Second level, free text.
                self._submit_text(b)
                return

            row = rows[min(self._palette.index, len(rows) - 1)]
            if not spaced:
                row = next((r for r in rows if r.value == word), row)

            if spaced and row.choices and row.value:
                # A second-level row that opens a third
                b.text = self._palette.compose(word, row.value) + " "
                b.cursor_position = len(b.text)
                self._palette.index = 0
                self.invalidate()
                return
            if spaced and row.prompt and row.value:
                # A choice that still wants something. Advance
                # again rather than submitting, or the
                # subcommand runs bare and lists instead of
                # acting.
                b.text = self._palette.compose(word, row.value) + " "
                b.cursor_position = len(b.text)
                self._palette.index = 0
                self.invalidate()
                return
            if spaced:
                sub = _arg.partition(" ")[0]
                value = f"{sub} {row.value}" if " " in _arg else row.value
                target = self._palette.compose(word, value)
            elif row.panel:
                # Its bare form is a destination, not a listing
                target = self._palette.compose(row.value)
            elif row.choices or row.prompt:
                # A command with a second level. Either way:
                # fill in the name, add the separator, and
                # stop.
                b.text = f"/{row.value} "
                b.cursor_position = len(b.text)
                self._palette.index = 0
                self.invalidate()
                return
            else:
                target = self._palette.compose(row.value)

            if target != b.text:
                b.text = target
                b.cursor_position = len(b.text)
            self._submit_text(b)

        # scrolling the transcript. eager=True so the focused TextArea
        # does not swallow these first.
        def page() -> int:
            """The transcript window's own height, less a row kept from the
            page before."""
            info = self.body.render_info
            if info is not None and info.window_height > 0:
                return max(1, info.window_height - 1)
            return max(1, self.height() - 6)

        @kb.add("pageup", eager=True)
        def _(event):
            self._follow = False
            self.body.vertical_scroll = max(
                0, self.body.vertical_scroll - page()
            )

        @kb.add("pagedown", eager=True)
        def _(event):
            self.body.vertical_scroll += page()
            # reaching the bottom re-arms auto-follow
            if self.body.vertical_scroll >= self._max_scroll():
                self._follow = True

        @kb.add("s-up", eager=True)
        def _(event):
            self._follow = False
            self.body.vertical_scroll = max(0, self.body.vertical_scroll - 3)

        @kb.add("s-down", eager=True)
        def _(event):
            self.body.vertical_scroll += 3
            if self.body.vertical_scroll >= self._max_scroll():
                self._follow = True

        @kb.add("c-home", eager=True)
        def _(event):
            self._follow = False
            self.body.vertical_scroll = 0

        @kb.add("c-end", eager=True)
        def _(event):
            self._follow = True
            self.scroll_to_end()

        @kb.add("c-r", eager=True)
        def _(event):
            """Fold or unfold the last thinking block."""
            self.transcript.toggle_folds("reasoning")
            self.invalidate()

        @kb.add("c-o", eager=True)
        def _(event):
            """Expand or re-fold the newest tool result."""
            self.transcript.toggle_folds(
                ("call", "output", "result", "step", "paste")
            )
            self.invalidate()

        @kb.add("tab", filter=asking_q, eager=True)
        def _(event):
            """Next question, or the review past the last one."""
            self._ask_tab(1)

        @kb.add("s-tab", filter=asking_q, eager=True)
        def _(event):
            self._ask_tab(-1)

        @kb.add(
            Keys.BracketedPaste,
            filter=Condition(
                lambda: get_app().current_buffer is self.input.buffer
            ),
        )
        def _(event):
            r"""A paste into the composer: a big one is one token, its text
            kept for Enter (`ui/pastes.py`); anything smaller is inserted as
            prompt_toolkit's own binding inserts it, line breaks made `\n`."""
            data = event.data.replace("\r\n", "\n").replace("\r", "\n")
            b = event.current_buffer
            if pastes.big(data):
                b.insert_text(pastes.token(pastes.add(data)))
            else:
                b.insert_text(data)

        @kb.add("c-v")
        def _(event):
            """Paste."""
            from yvsai.core import imaging
            from yvsai.ui import render

            box: list = []
            worker = threading.Thread(
                target=lambda: box.append(_clipboard_contents()),
                name="paste",
                daemon=True,
            )
            worker.start()
            worker.join(PASTE_WAIT)
            if not box:
                render.warn(
                    "the clipboard did not answer; nothing was pasted",
                    self.theme,
                )
                self.invalidate()
                return
            kind, data = box[0]
            if kind == "large":
                render.warn(
                    "what is on the clipboard is too large to paste (over "
                    f"{_clipboard.PASTE_MAX >> 20} MB); nothing was pasted",
                    self.theme,
                )
                self.invalidate()
                return
            if kind != "image":
                from prompt_toolkit.clipboard import ClipboardData

                text = data if kind == "text" else None
                if (
                    text
                    and event.current_buffer is self.input.buffer
                    and pastes.big(clean := _clipboard.scrub(text))
                ):
                    # A big one is a token, as a bracketed
                    # paste is.
                    event.current_buffer.insert_text(
                        pastes.token(pastes.add(clean))
                    )
                    return
                event.current_buffer.paste_clipboard_data(
                    ClipboardData(_clipboard.scrub(text))
                    if text
                    else event.app.clipboard.get_data()
                )
                if (
                    not text
                    and not self._clip_told
                    and (note := imaging.clipboard_help())
                ):
                    self._clip_told = True
                    render.warn(note, self.theme)
                    self.invalidate()
                return
            if self.on_image is None:
                return
            n = self.on_image(data)
            if n:
                event.current_buffer.insert_text(imaging.marker(n) + " ")

        @kb.add("backspace")
        def _(event):
            """A marker deletes whole."""
            from yvsai.core import imaging

            b = event.current_buffer
            n = imaging.marker_before(b.text, b.cursor_position)
            n = n or pastes.token_before(b.text, b.cursor_position)
            b.delete_before_cursor(n or event.arg)

        @kb.add("delete")
        def _(event):
            """The same, forwards."""
            from yvsai.core import imaging

            b = event.current_buffer
            n = imaging.marker_after(b.text, b.cursor_position)
            n = n or pastes.token_after(b.text, b.cursor_position)
            b.delete(n or event.arg)

        @kb.add("c-t", eager=True)
        def _(event):
            """Open the whole plan, or fold it back to the current item."""
            self._plan_open = not self._plan_open
            self.invalidate()

        @kb.add("c-l")
        def _(event):
            event.app.renderer.clear()

        board_up = Condition(
            lambda: (
                self._over_view() is not None
                and self._secret is None
                and self._appr is None
                and self._ask is None
                and self._aside is None
                and not self._help
                and not self._palette_open()
            )
        )
        board_enter = board_up & Condition(lambda: not self.input.buffer.text)

        @kb.add("up", filter=board_up, eager=True)
        def _(event):
            self._over_view().move(-1)

        @kb.add("down", filter=board_up, eager=True)
        def _(event):
            self._over_view().move(1)

        @kb.add("enter", filter=board_enter, eager=True)
        def _(event):
            self._over_view().enter()

        # A watch view standing in for the transcript
        # (`ui/sidewatch.py`): ←→ go to the other agents of the tree.
        # The board has no `other`.
        over_other = board_up & Condition(
            lambda: callable(getattr(self._over_view(), "other", None))
        )

        @kb.add("left", filter=over_other, eager=True)
        def _(event):
            self._over_view().other(-1)

        @kb.add("right", filter=over_other, eager=True)
        def _(event):
            self._over_view().other(1)

        # The side column, while it holds the keyboard. After the
        # board's, eager, so `matches[-1]` gives them the press over
        # the composer's own.
        column_up = Condition(self._column_has_keys)

        @kb.add("up", filter=column_up, eager=True)
        def _(event):
            self.side.move(-1)

        @kb.add("down", filter=column_up, eager=True)
        def _(event):
            self.side.move(1)

        @kb.add("pageup", filter=column_up, eager=True)
        def _(event):
            self.side.page(-1)

        @kb.add("pagedown", filter=column_up, eager=True)
        def _(event):
            self.side.page(1)

        @kb.add("home", filter=column_up, eager=True)
        def _(event):
            self.side.ends(False)

        @kb.add("end", filter=column_up, eager=True)
        def _(event):
            self.side.ends(True)

        @kb.add("left", filter=column_up, eager=True)
        def _(event):
            self.side.fold()

        @kb.add("right", filter=column_up, eager=True)
        def _(event):
            self.side.unfold()

        @kb.add("enter", filter=column_up, eager=True)
        def column_enter(event):
            self.side.activate()

        @kb.add("tab", filter=column_up, eager=True)
        def _(event):
            self.side.next_section(1)

        @kb.add("s-tab", filter=column_up, eager=True)
        def _(event):
            self.side.next_section(-1)

        # ^F, and the find bar's own keys.
        deciding = Condition(
            lambda: (
                self._secret is not None
                or self._appr is not None
                or self._ask is not None
            )
        )

        @kb.add("c-f", eager=True)
        def _(event):
            """Find."""
            if deciding():
                return
            if self.slots["over"]:
                # Find is the transcript's, and a view in
                # `over` stands in for it.
                return
            self.find.open()

        finding = Condition(self.find.focused) & ~deciding

        @kb.add("enter", filter=finding, eager=True)
        @kb.add("down", filter=finding, eager=True)
        def _(event):
            self.find.next()

        @kb.add("up", filter=finding, eager=True)
        def _(event):
            self.find.previous()

        # A command's dialog: last, so its keys win while it holds the
        # keyboard, and never over a card (`ui/dialog.py`).
        self.dialog.bind(kb, deciding)
        return kb

    # -- approval ---------------------------------------------------------

    def _open_ask(self, questions) -> None:
        """Put a set of questions on screen, starting at the first."""
        self._ask = list(questions)
        self._card_shown_at = self._now()
        self._ask_at = 0
        # `seen` is what keeps an unopened tab from answering itself.
        self._ask_saved = [
            {
                "index": 0,
                "picked": set() if q.multi else {0},
                "note": "",
                "seen": i == 0,
            }
            for i, q in enumerate(self._ask)
        ]
        self._load_tab()

    def _save_tab(self) -> None:
        if 0 <= self._ask_at < len(self._ask_saved):
            self._ask_saved[self._ask_at] = {
                "index": self._ask_index,
                "picked": set(self._ask_picked),
                "note": self._ask_buf.text,
                "seen": True,
            }

    def _load_tab(self) -> None:
        if 0 <= self._ask_at < len(self._ask_saved):
            st = self._ask_saved[self._ask_at]
            st["seen"] = True
        else:
            st = {"index": 0, "picked": set(), "note": ""}
        self._ask_index = st["index"]
        self._ask_picked = set(st["picked"])
        self._ask_buf.text = str(st["note"])
        self._ask_buf.cursor_position = len(self._ask_buf.text)

    def _ask_tab(self, delta: int) -> None:
        """Move between questions, and to the review past the last."""
        qs = self._ask_questions()
        if len(qs) < 2:
            return
        self._save_tab()
        self._ask_at = (self._ask_at + delta) % (len(qs) + 1)
        self._load_tab()
        self.invalidate()

    def _ask_move(self, delta: int) -> None:
        q = self._ask_now()
        if q is None or not q.rows():
            # A text question has no list to move through, and
            # dividing by its length on a key handler costs the
            # whole modal.
            return
        self._ask_index = (self._ask_index + delta) % len(q.rows())
        if not q.multi:
            # Single choice: moving IS choosing, so the tick
            # follows the cursor.
            self._ask_picked = {self._ask_index}
        self.invalidate()

    def _ask_toggle(self) -> None:
        q = self._ask_now()
        if q is None or not q.rows():
            return
        i = self._ask_index
        self._ask_picked.symmetric_difference_update({i})
        self.invalidate()

    def _ask_confirm(self) -> None:
        """Answer the question in front of you, and move on."""
        if not self._ask:
            return
        if len(self._ask_questions()) < 2 or self._ask_reviewing():
            self._resolve_ask(self._ask_answers())
            return
        self._ask_tab(1)

    def _resolve_ask(self, answers: list) -> None:
        # "Other" never appears here: _ask_answers drops it
        self._ask_answer = list(answers)
        self._ask = None
        self._ask_saved = []
        self._ask_at = 0
        self._ask_picked = set()
        self._ask_index = 0
        self._ask_buf.reset()
        self._ask_event.set()
        self._restore_focus()
        self.invalidate()

    def _focus_ask(self) -> None:
        """Focus moves on the event loop, not from the asking thread."""

        def _go():
            try:
                self._focus(self._ask_control)
            except Exception:  # noqa: BLE001
                pass

        loop = getattr(self.app, "loop", None)
        if loop is None:
            _go()
        else:
            loop.call_soon_threadsafe(_go)

    def ask_question(self, q, timeout: float = 600.0):
        """Put a question on screen and wait."""
        with self._ask_lock:
            questions = q if isinstance(q, list) else [q]
            self._open_ask(questions)
            self._ask_answer = [([], "") for _ in questions]
            self._ask_event.clear()
            self._focus_ask()
            self.invalidate()
            if not self._ask_event.wait(timeout):
                # Timed out. Not a refusal and not agreement.
                self._ask = None
                self.invalidate()
                return [([], "") for _ in questions]
            return self._ask_answer

    def _stop_the_turn(self) -> None:
        if self.busy and self.on_interrupt:
            self.on_interrupt()

    def _resolve_approval(self, choice: str) -> None:
        self._appr_choice = choice
        self._appr = None
        _render_hold_release()
        self._appr_event.set()
        self.invalidate()

    def _cancel_completion(self) -> None:
        """Drop any open completion state."""
        # Drop the state outright rather than cancel_completion(),
        # which internally does go_to_completion(None) and indexes the
        # completion list on the way out
        try:
            self.input.buffer.complete_state = None
        except Exception:  # noqa: BLE001
            pass

    def ask_approval(
        self,
        command: str,
        description: str,
        timeout: float = 300.0,
        asker: str | None = None,
        labels: dict | None = None,
        preview: dict | None = None,
        reason: str = "",
    ) -> str:
        """Called from the worker thread."""
        with self._appr_lock:
            return self._ask_approval_locked(
                command, description, timeout, asker, labels, preview, reason
            )

    def _ask_approval_locked(
        self,
        command: str,
        description: str,
        timeout: float,
        asker: str | None = None,
        labels: dict | None = None,
        preview: dict | None = None,
        reason: str = "",
    ) -> str:
        self._cancel_completion()
        # `asker` is a slot rather than a convention.
        card = {
            "command": command,
            "description": description,
            "asker": asker,
            "labels": dict(labels or {}),
        }
        if reason:
            from yvsai.ui import fog as _fog

            card["reason"] = _fog._flat(str(reason)).strip()
        # An edit's diff, read before it runs (`EditFile.preview`): the
        # card shows the change it asks about, not only the file's
        # name.
        if preview and preview.get("kind") == "diff":
            card["preview"] = preview
        # Put up whole, in one assignment.
        self._appr = card
        self._card_shown_at = self._now()
        if not asker:
            from yvsai.ui import render as _render

            _render.hold_live("waiting")
        self._appr_index = len(self.APPR_CHOICES) - 1  # deny
        self._appr_choice = "deny"
        self._appr_off = 0
        self._appr_event.clear()
        self.invalidate()
        if not self._appr_event.wait(timeout):
            self._appr = None
            _render_hold_release()
            self.invalidate()
            from yvsai.tools.permissions import UNANSWERED

            return UNANSWERED
        return self._appr_choice

    # -- output -----------------------------------------------------------

    def _link_at(self, y: int, x: int) -> str | None:
        """The link or the existing path under a click, or None."""
        get_line, count = self.transcript.rows()
        if not 0 <= y < count:
            return None
        return _opener.at_cell(get_line(y), x)

    def open_link(self, target: str) -> bool:
        """Hand a path or URL to the desktop."""
        import traceback as _tb

        trace.event(
            "open_link",
            target=target,
            caller=[
                f.strip().split("\n")[0] for f in _tb.format_stack()[-5:-1]
            ],
        )
        return _opener.launch(target, self.on_open_failed)

    def _open_failed(self, target: str, why: str) -> None:
        why = _clipboard.scrub(why).replace("\n", " ")
        if self.toasts is not None:
            self.toasts.push(
                "⚠",
                "could not open",
                [*_opener.say(target, self._toast_cells(), rows=2), why],
                "bad",
            )

    def _toast_cells(self) -> int:
        """The cells a toast's body row holds (`toasts.Toasts.rows`)."""
        try:
            return max(8, int(self.toasts.toast_width()) - 4)
        except Exception:  # noqa: BLE001
            return 32

    def _clip_write(self, text: str) -> list[str]:
        return _clipboard.write(text, out=getattr(self.app, "output", None))

    def _end_drag(self) -> None:
        """The button came up after a drag: read what it covered and copy it."""
        get_line, count = self.transcript.rows()
        sp = self.selection.span()
        sources = (
            self.transcript.sources_between(sp[0][0], sp[1][0]) if sp else {}
        )
        self.selection.finish(get_line, count, sources)
        if not self.copy_selection():
            self.selection.clear()
        self.invalidate()

    def _selection_live(self) -> bool:
        """Whether there is a selection a user can see, and so one a key may
        answer."""
        s = self.selection
        if not s.active:
            return False
        if self.transcript.cuts != self._sel_cuts:
            s.clear()
            self.invalidate()
            return False
        if not s.dragging:
            get_line, count = self.transcript.rows()
            if not s.showing(get_line, count):
                s.clear()
                self.invalidate()
                return False
        return self._over_view() is None

    def copy_selection(self) -> bool:
        """Copy the selection's text again, and say so in the corner."""
        text = self.selection.text
        if not self._selection_live() or not text:
            return False
        self._copy_text(text)
        return True

    def _copy_text(self, text: str) -> None:
        # The app's own clipboard as well, so a copy then ^V works with
        # no desktop tool to read it back (`^V` falls through to it).
        try:
            self.app.clipboard.set_text(_clipboard.scrub(text))
        except Exception:  # noqa: BLE001
            pass
        used = self.clip_write(text) or []
        n = text.count("\n") + 1
        lines = [f"{len(text):,} characters"]
        if _clipboard.too_large(text):
            lines.append("too large for the terminal's clipboard")
            if not used:
                lines.append("^V here still pastes it")
        if self.toasts is not None:
            self.toasts.push(
                "⧉",
                f"copied {n} line{'' if n == 1 else 's'}",
                lines,
            )
        trace.event("copy", lines=n, chars=len(text), via=list(used))

    def _mouse_report(self, event) -> object:
        """A terminal's mouse report, handed to what is drawn under it."""
        parsed = _parse_mouse(event.data)
        if parsed is None:
            return NotImplemented
        button, kind, mods, x, y = parsed
        renderer = event.app.renderer
        if not renderer.height_is_known:
            return NotImplemented
        try:
            y -= renderer.rows_above_layout
        except Exception:  # noqa: BLE001
            return NotImplemented
        if kind == MouseEventType.MOUSE_DOWN:
            self._press = None
            if self.selection.dragging:
                self.selection.clear()
                self.invalidate()
        info = self.body.render_info
        if (
            self.selection.dragging
            and info is not None
            and kind in (MouseEventType.MOUSE_MOVE, MouseEventType.MOUSE_UP)
        ):
            top, left = info._y_offset, info._x_offset
            bottom = top + max(1, info.window_height) - 1
            right = left + max(1, info.window_width) - 1
            if y < top:
                y, x = top, left
            elif y > bottom:
                y, x = bottom, right
            x = min(max(x, left), right)
        handler = renderer.mouse_handlers.mouse_handlers[y][x]
        self._raw = (y, x)
        try:
            return handler(
                MouseEvent(
                    position=Point(x=x, y=y),
                    event_type=kind,
                    button=button,
                    modifiers=mods,
                )
            )
        finally:
            self._raw = None

    def _landed(self, y: int, x: int) -> str:
        """Where the report being dispatched really was, against content cell
        (`y`, `x`) that prompt_toolkit made of it."""
        raw, info = self._raw, self.body.render_info
        if raw is None or info is None:
            return "cell"
        at = info._rowcol_to_yx.get((y, x))
        if at is None or at[0] != raw[0]:
            return "off"
        # A wide glyph is one content cell over two screen cells, and
        # the map names the first: its right half is the glyph too.
        nxt = info._rowcol_to_yx.get((y, x + 1))
        if nxt is not None and nxt[0] == at[0] and nxt[1] > at[1]:
            end = nxt[1]
        else:
            end = at[1] + max(1, self._glyph_width(y, x))
        return "cell" if at[1] <= raw[1] < end else "row"

    def _glyph_width(self, y: int, x: int) -> int:
        from prompt_toolkit.utils import get_cwidth

        get_line, count = self.transcript.rows()
        if not 0 <= y < count:
            return 1
        text = "".join(
            f[1] for f in get_line(y) if "ZeroWidthEscape" not in f[0]
        )
        return get_cwidth(text[x]) if 0 <= x < len(text) else 1

    def _click_open(self, target: str, y: int) -> None:
        """Open what a click landed on, the toast first: a user sees the target
        named before anything starts, whatever starts."""
        now = time.monotonic()
        last = self._last_open
        self._last_open = (target, now)
        if last and last[0] == target and now - last[1] < OPEN_AGAIN:
            return
        if self.toasts is not None:
            self.toasts.push(
                "⤷", "opening", _opener.say(target, self._toast_cells())
            )
        trace.event("mouse_open", target=target, y=y)
        ok = self.open_link(target)
        if self.on_link:
            self.on_link(target, ok)

    def _on_mouse(self, event: MouseEvent):
        """Wheel scrolls the transcript; a click on a path opens it.

        A click is traced as `fold_toggle` or, when it opens a link, `mouse_link`."""
        if event.event_type == MouseEventType.MOUSE_UP:
            # A fold is toggled by clicking it
            press, self._press = self._press, None
            if press is None:
                return NotImplemented
            y, x = event.position.y, event.position.x
            py, px, exact = press
            if self.selection.moved or py != y or abs(px - x) > 1:
                self._end_drag()
                return None
            if self.selection.clear():
                self.invalidate()
            y, x = py, px
            if exact == "off":
                return NotImplemented
            blk = self.transcript.block_at_line(y)
            if blk is not None:
                self.transcript.toggle(blk)
                trace.event(
                    "fold_toggle",
                    kind=blk.kind,
                    collapsed=blk.collapsed,
                    row=y,
                )
                return None
            mods = {
                getattr(m, "name", str(m))
                for m in (getattr(event, "modifiers", None) or ())
            }
            link = self._link_at(y, x)
            # VS Code opens a link under Ctrl+click itself and this
            # program sees the same click.
            if (
                link
                and mods & {"CONTROL", "ALT"}
                and os.environ.get("TERM_PROGRAM") == "vscode"
            ):
                return None
            target = self.transcript.target_at_line(y) or link
            if isinstance(target, _opener.Cut):
                # Text the row does not hold whole: say why
                # nothing opens, rather than open the piece the
                # row has.
                if exact == "cell" and self.toasts is not None:
                    self.toasts.push(
                        "⚠",
                        "not opened",
                        ["the address goes on past this row"],
                        tone="bad",
                    )
                return None
            if target and exact == "cell":
                self._click_open(target, y)
                return None
            return NotImplemented
        if event.event_type == MouseEventType.MOUSE_DOWN:
            # Remembered and not acted on.
            if event.button != MouseButton.LEFT:
                # Right and middle are the terminal's menu and
                # X11's paste: nothing here starts on them, and
                # the release finds no press to answer.
                self._press = None
                return NotImplemented
            y, x = event.position.y, event.position.x
            self._press = (y, x, self._landed(y, x))
            self._sel_cuts = self.transcript.cuts
            if self.selection.begin(y, x):
                self.invalidate()
            return NotImplemented
        if event.event_type == MouseEventType.MOUSE_MOVE:
            if self.selection.dragging and event.button == MouseButton.NONE:
                self._press = None
                self._end_drag()
                return None
            if self.selection.extend(event.position.y, event.position.x):
                self.invalidate()
                return None
            return NotImplemented
        if event.event_type == MouseEventType.SCROLL_UP:
            self._follow = False
            self.body.vertical_scroll = max(0, self.body.vertical_scroll - 3)
            return None
        if event.event_type == MouseEventType.SCROLL_DOWN:
            self.body.vertical_scroll += 3
            if self.body.vertical_scroll >= self._max_scroll():
                self._follow = True  # back at the bottom, resume
            return None
        return NotImplemented  # let pt handle clicks

    def _tail_point(self) -> Point:
        """Where the view should sit."""
        # Fresh count, so following never lags a frame. Overshoot from
        # a write landing mid-render is clamped in
        # _ScrollControl.create_content.
        last = max(0, self.transcript.line_count() - 1)
        if self._follow:
            return Point(x=0, y=last)
        return Point(x=0, y=min(last, self.body.vertical_scroll))

    def _max_scroll(self) -> int:
        return max(0, self.transcript.rendered_lines - (self.height() - 5))

    def scroll_to_end(self) -> None:
        self._follow = True
        self.body.vertical_scroll = self._max_scroll()

    def invalidate(self) -> None:
        try:
            self.app.invalidate()
        except Exception:  # noqa: BLE001
            pass

    def set_title(self, text: str) -> None:
        """Name the terminal window after the conversation."""
        name = " ".join(str(text or "").split())
        title = f"✦ yvsai · {name}" if name else "✦ yvsai"
        try:
            self.app.output.set_title(title)
        except Exception:  # noqa: BLE001
            pass

    def run_detached(self, fn):
        """Run `fn` with the terminal handed back, from a worker thread."""
        import threading as _th
        from prompt_toolkit.application import run_in_terminal

        done = _th.Event()
        box: dict = {}

        async def _go():
            try:
                box["result"] = await run_in_terminal(fn, in_executor=True)
            except Exception as e:  # noqa: BLE001
                box["error"] = e
            finally:
                done.set()

        loop = self.app.loop
        if loop is None:  # no app running: just call it
            return fn()
        import asyncio

        asyncio.run_coroutine_threadsafe(_go(), loop)
        done.wait(timeout=3600)
        if "error" in box:
            raise box["error"]
        return box.get("result")

    def restore_input(self, text: str) -> None:
        """Put text back in the composer, ahead of whatever is there."""
        if not text:
            return
        buf = self.input.buffer
        existing = buf.text
        buf.text = f"{text}\n{existing}" if existing else text
        buf.cursor_position = len(buf.text)
        self.invalidate()

    def set_busy(self, busy: bool) -> None:
        """Mark a turn as running."""
        self.busy = busy
        self.invalidate()

    def run(self) -> None:
        try:
            self.app.run()
        finally:
            # The user's shell goes with the program, its
            # foreground job with it.
            self.shell_pane.end()

    def exit(self) -> None:
        try:
            self.app.exit()
        except Exception:  # noqa: BLE001
            pass
