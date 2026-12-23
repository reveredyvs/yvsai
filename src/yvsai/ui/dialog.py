"""Command dialogs: a bare command opens a list that owns the keyboard."""

from __future__ import annotations

import contextlib
import threading
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from dataclasses import field as dfield
from typing import Any

from prompt_toolkit.buffer import Buffer
from prompt_toolkit.filters import Condition
from prompt_toolkit.layout import HSplit, VSplit, Window
from prompt_toolkit.layout.containers import ConditionalContainer
from prompt_toolkit.layout.controls import (
    BufferControl,
    FormattedTextControl,
)
from prompt_toolkit.keys import Keys
from prompt_toolkit.layout.dimension import Dimension as D
from prompt_toolkit.layout.processors import AfterInput, ConditionalProcessor

from yvsai.ui import dialog_look as L

TOGGLE = "toggle"
CHOICE = "choice"
NUMBER = "number"
TEXT = "text"
PICK = "pick"
ACTION = "action"
KINDS = (TOGGLE, CHOICE, NUMBER, TEXT, PICK, ACTION)

# What a page is. The root is a LIST (or a FIELD, for a command whose words are
# the point).
LIST = "list"
VALUES = "values"
ACTS = "acts"
DETAIL = "detail"
FIELD = "field"
PAGES = (LIST, VALUES, ACTS, DETAIL, FIELD)

# The key of a row that only goes back a level (`back_row`).
BACK = "back"
# What a row says when the page it opens could not be built.
UNOPENED = "could not open this"

# The two answers of a confirm, in the card's order: the highlighted one
# changes nothing.
KEEP = "Keep it"
CHANGE = "Change it"

QUEUED = "queued — runs when this turn ends"
KEPT = "kept as it was"

# The description under the rows: two rows of it at most, and the second ends
# in an ellipsis when the help is longer.
DESC_ROWS = 2
# A choice with more values than this opens its list on ← → rather than
# stepping, since every step is a command sent.
LONG = 12
# A root list this short, on one tab, draws no search box.
SHORT = 3
# A field shows at most this many completions: a completer that answers a
# thousand paths still costs a frame what fits.
COMPLETIONS = 50
# A dialog rises into its room as it opens: a third, two thirds, then whole, a
# frame apart (the picker design's "Motion").
RISE_FRAMES = 3
RISE_FRAME = 0.04

_UNSET = object()
_OPENING = object()


def _cells(text: str) -> int:
    from yvsai.ui.render import visible_len

    return visible_len(str(text))


def _crop(text: str, cells: int) -> str:
    """`text` cropped to `cells` cells, whole glyphs only, an ellipsis where
    something was cut."""
    text = str(text)
    if cells <= 0:
        return ""
    if _cells(text) <= cells:
        return text
    out, used = [], 0
    for ch in text:
        w = _cells(ch)
        if used + w > cells - 1:
            break
        out.append(ch)
        used += w
    return "".join(out) + "…"


def _pad(text: str, cells: int) -> str:
    text = _crop(text, cells)
    return text + " " * max(0, cells - _cells(text))


def one_line(text: Any) -> str:
    """A name from outside as one printable line."""
    s = str(text if text is not None else "")
    return "".join(ch if ch.isprintable() else " " for ch in s).strip()


def code_line(text: Any) -> str:
    """Drawn through `one_line`, which strips, a unit file's `[Service]` and
    its ` ExecStart=` read flush left."""
    s = str(text if text is not None else "").expandtabs(4)
    return "".join(ch if ch.isprintable() else " " for ch in s).rstrip()


@dataclass
class Row:
    """One line of a dialog."""

    key: str
    label: str
    kind: str
    help: str | Callable[[], str] = ""
    get: Callable[[], Any] | None = None
    default: Any = _UNSET
    values: Sequence = ()
    line: Callable[[Any], str] | None = None
    check: Callable[[str], Any] | None = None
    confirm: Callable[[Any, Any], str | None] | None = None
    note: Callable[[], str] | None = None
    show: Callable[[Any], str] | None = None
    live: bool = True
    off: str = ""
    words: str = ""
    # A pick that ends the dialog: choosing a conversation to resume is the
    # whole errand, choosing a setting's value is not.
    closes: bool = False
    # What a pick row says beside its name, where that is not its whole
    # description
    tail: str = ""
    # What else can be done with the thing a pick row names
    acts: Sequence[tuple] = ()
    keep: Callable[[Any], None] | None = None
    # The page behind the row, built when it is opened and never on a
    # frame.
    page: Callable[[], Page] | None = None
    # A second, muted line under the label ("2 h ago · 14 messages").
    meta: str | Callable[[], str] = ""
    # The heading the row is listed under, where a page groups its rows.
    group: str = ""
    # A value of its own on a pick row, stepped with ← → (`/model`'s
    # effort): each step is the dial's line, sent as any value is.
    dial: Dial | None = None
    # A text row's write-in: what the field says while it is empty, and
    # what it offers as it is typed (`Field.complete`'s shape).
    placeholder: str = ""
    complete: Callable[[str], list[tuple[str, str]]] | None = None
    # What Enter does on a row that composes no line. For what a line must
    # never carry and what no command does.
    run: Callable[[], None] | None = None

    def value(self) -> Any:
        if self.get is None:
            return None
        try:
            return self.get()
        except Exception:  # noqa: BLE001
            return None

    def said(self) -> str:
        """The row's description."""
        if callable(self.help):
            try:
                return str(self.help() or "")
            except Exception:  # noqa: BLE001
                return ""
        return self.help or ""

    def has_default(self) -> bool:
        return self.default is not _UNSET

    def shown(self, v: Any) -> str:
        if self.show is not None:
            try:
                return one_line(self.show(v))
            except Exception:  # noqa: BLE001
                pass
        if self.kind == TOGGLE:
            return "on" if v else "off"
        if v is None:
            return "—"
        if isinstance(v, str) and not v:
            return "—"
        return one_line(v)


@dataclass
class Spec:
    """What a dialog shows."""

    title: str
    tabs: list[tuple[str, list[Row]]]
    start: str = ""
    on_close: Callable[[], None] | None = None
    # A sentence under the rows when the highlighted row has no help.
    about: str = ""
    # What the filter holds as it opens: `/set sand` is a slip, and a
    # filter is what a slip wants.
    filter: str = ""
    # Draw the one tab's rows as a slider (`ui/slider.py`). `/think` is the
    # one that asks.
    slider: bool = False
    # What Enter does, in the slider's key line: "use and save".
    use: str = "use"
    # A standing sentence under the level's own, where there is one.
    note: str = ""
    # The slider's right-hand column (`Dialog._side`): `side(width)` is its
    # rows as fragments, `side_width` the cells it asks for, and Tab calls
    # `on_tab`
    side: Callable | None = None
    side_width: int = 0
    on_tab: Callable | None = None
    under: Callable | None = None
    # A muted word beside the title ("99 settings"), and what the search
    # row says before anything is typed.
    subtitle: str | Callable[[], str] = ""
    placeholder: str = ""
    # A root that is a text field: the command's words are the point.
    field: Field | None = None
    # A root that is a page of words over its rows (`/trust`: the folder,
    # what trusting it loads, then Trust / Stop trusting / Back).
    facts: list[tuple[str, str]] = dfield(default_factory=list)
    text: str = ""
    code: list[str] = dfield(default_factory=list)
    on_move: Callable[[Row], None] | None = None


@dataclass
class Field:
    """A text field: what it is called, the line it sends, what it says while
    empty, what it holds as it opens, a check that raises ValueError with the
    sentence the field then shows, and completions."""

    label: str
    line: Callable[[str], str]
    placeholder: str = ""
    initial: str = ""
    check: Callable[[str], Any] | None = None
    complete: Callable[[str], list[tuple[str, str]]] | None = None
    closes: bool = True
    # Enter with nothing typed still sends.
    empty: bool = False


@dataclass
class Dial:
    """A value of a pick row's own, stepped with ← →."""

    get: Callable[[], str]
    values: Callable[[], Sequence[str]]
    line: Callable[[str], str]
    show: Callable[[str], str] | None = None
    role: Callable[[str], str] | None = None
    # What the dial is, for the key line: "←/→ for effort".
    name: str = ""


@dataclass
class Page:
    """One level of a dialog."""

    kind: str
    title: str
    subtitle: str = ""
    about: str = ""
    tabs: list[tuple[str, list[Row]]] = dfield(default_factory=list)
    facts: list[tuple[str, str]] = dfield(default_factory=list)
    text: str = ""
    section: tuple[str, list[tuple[str, str, bool]]] | None = None
    code: list[str] = dfield(default_factory=list)
    field: Field | None = None
    row: Row | None = None
    items: list[tuple[Any, str]] = dfield(default_factory=list)
    tab: int = 0
    sel: int = 0
    off: int = 0
    search: str = ""
    # A VALUES page that ends in "write a value…".
    writein: bool = False
    # How far a DETAIL page's words are scrolled, by PgUp and PgDn.
    top: int = 0


def field_spec(
    title: str, about: str, field: Field, rows: Sequence[Row] = ()
) -> Spec:
    """A dialog that is a text field: the sentence, the field, and any rows
    under it (`/qq`'s last answer, `/goal`'s clear)."""
    return Spec(title, [("", list(rows))], about=about, field=field)


def back_row(label: str = "Back") -> Row:
    """The last row of a page that only goes back a level."""
    return Row(BACK, label, ACTION, help="Back to where this was opened.")


class Dialog:
    """The one dialog a Screen holds."""

    def __init__(self, screen) -> None:
        self.screen = screen
        self.spec: Spec | None = None
        # The pages, root first. Esc takes the top one off; the dialog
        # closes when the root would go.
        self.stack: list[Page] = []
        self.receipts: dict[str, str] = {}
        self.error: dict[str, str] = {}
        self._want_focus = False
        # The confirm this dialog has on the question card, while it is
        # there: Escape asks whose the card is (`owns_card`).
        self._asking = None
        # The threads of this dialog's own rows that are asking for a
        # secret right now
        self._secret_askers: set[int] = set()
        self._rows_key = None
        self._rows: list[Row] = []
        self._label_cells = 8
        self._comp_key = None
        self._comps: list[tuple[str, str]] = []
        self._detail_key = None
        self._detail_lines: list = []
        self._detail_cut = False
        self._detail_step = 1
        # A test's stand-in for the loop's call_later: (delay, fn).
        self.later = None
        self._rise: int | None = None
        # Set while the filter is put back by the dialog itself, so the
        # change does not throw the highlight to the top.
        self._restoring = False
        self._move_told: Any = None
        # Read-only under a slider: nothing typed means anything there,
        # and a letter in the filter would hide every level.
        self.filter = Buffer(
            multiline=False, read_only=Condition(self.is_slider)
        )
        self.filter.on_text_changed += self._filtered
        self.entry = Buffer(multiline=False)
        self.filter_control = BufferControl(
            buffer=self.filter,
            input_processors=[
                ConditionalProcessor(
                    AfterInput(self._placeholder, style="class:picker.desc"),
                    Condition(
                        lambda: (
                            not self.filter.text and bool(self._placeholder())
                        )
                    ),
                )
            ],
        )
        self.entry.on_text_changed += self._typed
        # A field says what goes in it while it is empty.
        self.entry_control = BufferControl(
            buffer=self.entry,
            input_processors=[
                ConditionalProcessor(
                    AfterInput(self._hint, style="class:picker.desc"),
                    Condition(
                        lambda: not self.entry.text and bool(self._hint())
                    ),
                )
            ],
        )
        self.filter_window = Window(
            self.filter_control,
            height=D.exact(1),
            dont_extend_height=True,
            style="class:appr",
            always_hide_cursor=Condition(
                lambda: self.is_slider() or not self._search_shown()
            ),
        )
        self.entry_window = Window(
            self.entry_control,
            height=D.exact(1),
            dont_extend_height=True,
            style="class:appr",
        )
        self.container = self._build()

    # -- the stack -----------------------------------------------------

    @property
    def page(self) -> Page | None:
        return self.stack[-1] if self.stack else None

    def depth(self) -> int:
        return len(self.stack)

    def _kind(self) -> str:
        page = self.page
        return page.kind if page is not None else LIST

    def _lists_rows(self) -> bool:
        """The top page holds rows (a list or a detail), not items or a field."""
        return self._kind() in (LIST, DETAIL)

    @property
    def sub(self) -> Page | None:
        page = self.page
        return (
            page if page is not None and page.kind in (VALUES, ACTS) else None
        )

    @property
    def writing_row(self) -> Row | None:
        """The row a write-in is for, while one is on top."""
        page = self.page
        if page is not None and page.kind == FIELD:
            return page.row
        return None

    @property
    def tab(self) -> int:
        page = self.page
        return page.tab if page is not None else 0

    @tab.setter
    def tab(self, v: int) -> None:
        if self.page is not None:
            self.page.tab = v

    @property
    def sel(self) -> int:
        page = self.page
        return page.sel if page is not None else 0

    @sel.setter
    def sel(self, v: int) -> None:
        if self.page is not None:
            self.page.sel = v

    @property
    def off(self) -> int:
        page = self.page
        return page.off if page is not None else 0

    @off.setter
    def off(self, v: int) -> None:
        if self.page is not None:
            self.page.off = v

    def push(self, page: Page) -> None:
        """Put `page` on top."""
        top = self.page
        if top is not None:
            top.search = self.filter.text
        self.stack.append(page)
        self._set_filter(page.search)
        if page.kind == FIELD:
            text = page.field.initial if page.field is not None else ""
            self.entry.text = text
            self.entry.cursor_position = len(text)
            self._focus(self.entry_window)
        else:
            self._focus(self.filter_window)
        self._tell_move()
        self.screen.invalidate()

    def pop(self) -> None:
        """The root never goes this way; Esc on it closes the dialog."""
        if len(self.stack) < 2:
            return
        gone = self.stack.pop()
        if gone.kind == FIELD:
            self._quiet_reset(self.entry)
        self._set_filter(self.page.search)
        self._focus(
            self.filter_window
            if self.page.kind != FIELD
            else self.entry_window
        )
        self._tell_move()
        self.screen.invalidate()

    def _tell_move(self) -> None:
        spec = self.spec
        if spec is None or spec.on_move is None or not self.stack:
            return
        if self._move_told is _OPENING or not self._lists_rows():
            return
        row = self.current()
        if row is None or row is self._move_told:
            return
        self._move_told = row
        try:
            spec.on_move(row)
        except Exception:  # noqa: BLE001
            pass

    def _set_filter(self, text: str) -> None:
        self._restoring = True
        try:
            self.filter.text = text
            self.filter.cursor_position = len(text)
        finally:
            self._restoring = False

    def _focus(self, window) -> None:
        """Move the keyboard to one of the dialog's own windows."""
        if self._deciding():
            self._want_focus = True
            return
        try:
            self.screen._focus(window)
        except Exception:  # noqa: BLE001
            pass

    def _open_page(self, row: Row) -> None:
        """Build the page behind `row` and put it on top."""
        try:
            page = row.page()
        except Exception:  # noqa: BLE001
            page = None
        if not isinstance(page, Page):
            self.receipts[row.key] = UNOPENED
            self.screen.invalidate()
            return
        page.row = page.row or row
        self.push(page)

    # -- state ---------------------------------------------------------

    @property
    def is_open(self) -> bool:
        return self.spec is not None

    def is_slider(self) -> bool:
        return self.spec is not None and self.spec.slider

    def focused(self) -> bool:
        """The filter has the keyboard: the dialog's own keys apply."""
        try:
            return (
                self.screen.app.layout.current_control is self.filter_control
            )
        except Exception:  # noqa: BLE001
            return False

    def writing(self) -> bool:
        """A write-in has the keyboard: ← → move its cursor."""
        try:
            return self.screen.app.layout.current_control is self.entry_control
        except Exception:  # noqa: BLE001
            return False

    def holds(self) -> bool:
        return self.focused() or self.writing()

    def home(self):
        """Where the keyboard goes back to while the dialog is open."""
        return (
            self.entry_window if self._kind() == FIELD else self.filter_window
        )

    def open(self, spec: Spec) -> None:
        """Safe from any thread: the state is set here and the keyboard moved
        on the event loop, which is the only thread the layout may be touched
        from."""
        was = self.spec
        if was is not None and was.on_close is not None and was is not spec:
            self._told(was)
        self.spec = spec
        self._rows_key = None
        self.receipts, self.error = {}, {}
        self._quiet_reset(self.filter)
        self._quiet_reset(self.entry)
        self.stack = [self._root(spec)]
        if spec.field is not None:
            text = spec.field.initial
            self.entry.text = text
            self.entry.cursor_position = len(text)
        if spec.start:
            self._land_on(spec.start)
        if spec.filter:
            # The row a filter opens on is where the dialog opened,
            # not a move: `on_move` hears nothing until the
            # baseline below.
            self._move_told = _OPENING
            self.filter.text = spec.filter
            self.filter.cursor_position = len(spec.filter)
        self._move_told = self.current() if self._lists_rows() else None
        sc = self.screen
        if self.container not in sc.slots["bar"]:
            sc.slots["bar"].append(self.container)
        self._want_focus = True
        self._rise = None
        if not spec.slider and self._motion():
            self._rise = 1
            if not self._after(RISE_FRAME, lambda: self._risen(spec)):
                self._rise = None
            self._list_look().moved()
        self._on_loop(self._take)
        sc.invalidate()

    @staticmethod
    def _root(spec: Spec) -> Page:
        subtitle = spec.subtitle
        if callable(subtitle):
            try:
                subtitle = str(subtitle() or "")
            except Exception:  # noqa: BLE001
                subtitle = ""
        words = bool(spec.facts or spec.text or spec.code)
        return Page(
            FIELD if spec.field is not None else (DETAIL if words else LIST),
            spec.title,
            subtitle=subtitle,
            about=spec.about,
            tabs=list(spec.tabs),
            facts=list(spec.facts),
            text=spec.text,
            code=list(spec.code),
            field=spec.field,
            # On a field the highlight starts on the field itself.
            sel=-1 if spec.field is not None else 0,
        )

    def _take(self) -> None:
        sc = self.screen
        # One surface in front: the find bar would hold the keyboard
        # the dialog has just been given.
        try:
            if sc.find.is_open:
                sc.find.close()
        except Exception:  # noqa: BLE001
            pass
        self._grab()

    def _grab(self) -> None:
        """Take the keyboard, unless a card has it or the shell does."""
        sc = self.screen
        if not self.is_open or self._deciding():
            return
        try:
            sc._focus(self.home())
        except Exception:  # noqa: BLE001
            return
        if self.holds():
            self._want_focus = False

    def close(self) -> None:
        if self.spec is None:
            return
        spec = self.spec
        self.spec = None
        self.stack = []
        self._rise = None
        self.receipts, self.error = {}, {}
        self._quiet_reset(self.filter)
        self._quiet_reset(self.entry)
        sc = self.screen
        if self.container in sc.slots["bar"]:
            sc.slots["bar"].remove(self.container)
        self._want_focus = False
        self._told(spec)
        # Every route out comes here so here is where the net change is
        # owed.
        closed = getattr(sc, "on_dialog_closed", None)
        if callable(closed):
            try:
                closed()
            except Exception:  # noqa: BLE001
                pass
        self._on_loop(sc._restore_focus)
        sc.invalidate()

    def escape(self) -> None:
        page = self.page
        if page is not None and page.kind == FIELD:
            initial = page.field.initial if page.field is not None else ""
            if self.entry.text != initial:
                self.entry.text = initial
                self.entry.cursor_position = len(initial)
                self.error.pop(self._field_key(), None)
                self.screen.invalidate()
                return
        elif self.filter.text:
            self._clear_search()
            return
        if self.depth() > 1:
            self.pop()
            return
        self.close()

    def _clear_search(self) -> None:
        keep = None
        if self._lists_rows():
            row = self.current()
            keep = row.key if row is not None else None
        # The emptied search throws the highlight to the top for a
        # moment before it is put back: `on_move` hears where it lands,
        # not that.
        told, self._move_told = self._move_told, _OPENING
        self.filter.text = ""
        self._move_told = told
        if keep is not None:
            self._land_on(keep)
        self._tell_move()
        self.screen.invalidate()

    @staticmethod
    def _told(spec: Spec) -> None:
        fn, spec.on_close = spec.on_close, None
        if fn is not None:
            try:
                fn()
            except Exception:  # noqa: BLE001
                pass

    def _on_loop(self, fn) -> None:
        loop = getattr(self.screen.app, "loop", None)
        if loop is None:
            fn()
            return
        try:
            loop.call_soon_threadsafe(fn)
        except RuntimeError:  # the loop has gone
            fn()

    @staticmethod
    def _quiet_reset(buf: Buffer) -> None:
        try:
            buf.reset()
        except Exception:  # noqa: BLE001
            pass

    def _deciding(self) -> bool:
        sc = self.screen
        return (
            getattr(sc, "_secret", None) is not None
            or getattr(sc, "_appr", None) is not None
            or getattr(sc, "_ask", None) is not None
        )

    # -- what is listed ------------------------------------------------

    def tabs(self) -> list[tuple[str, list[Row]]]:
        page = self.page
        if page is None or page.kind in (VALUES, ACTS):
            return []
        return list(page.tabs)

    def rows(self) -> list[Row]:
        """The rows on offer now: a filter searches every tab, as the settings
        of one tab are not where somebody looking for `sandbox` from "sampling"
        would think to look."""
        tabs = self.tabs()
        if not tabs:
            return []
        q = self.filter.text.strip().lower()
        key = (id(self.page), self.tab, q)
        if key == self._rows_key:
            return self._rows
        if not q:
            out = list(tabs[min(self.tab, len(tabs) - 1)][1])
        else:
            words = q.split()
            out = []
            for name, rows in tabs:
                for r in rows:
                    hay = f"{r.label} {r.key} {r.words} {name}".lower()
                    if all(w in hay for w in words):
                        out.append(r)
            # What a row is called comes first: "sand" listed a row
            # found only by its key or its words above the row
            # named Sandbox.
            out.sort(
                key=lambda r: (
                    0
                    if all(w in one_line(r.label).lower() for w in words)
                    else 1
                )
            )
        self._rows_key, self._rows = key, out
        self._label_cells = max(
            (_cells(one_line(r.label)) for r in out), default=8
        )
        return out

    def items(self) -> list[tuple[Any, str]]:
        """A row's list, filtered by what is typed."""
        sub = self.sub
        if sub is None:
            return []
        q = self.filter.text.strip().lower()
        if not q:
            return list(sub.items)
        return [it for it in sub.items if q in str(it[1]).lower()]

    def current(self) -> Row | None:
        page = self.page
        if (
            page is not None
            and page.row is not None
            and (page.kind in (VALUES, ACTS) or page.kind == FIELD)
        ):
            return page.row
        rows = self.rows()
        if not rows:
            return None
        return rows[max(0, min(self.sel, len(rows) - 1))]

    def _land_on(self, key: str) -> None:
        for t, (_name, rows) in enumerate(self.tabs()):
            for i, r in enumerate(rows):
                if r.key == key:
                    self.tab, self.sel = t, i
                    return

    def _filtered(self, _buf=None) -> None:
        if not self._restoring:
            self.sel = 0
            self.off = 0
            self._tell_move()
        self.screen.invalidate()

    # -- keys ----------------------------------------------------------

    def move(self, n: int) -> None:
        was = self.sel
        if self.sub is not None:
            items = self.items()
            if items:
                self.sel = max(0, min(len(items) - 1, self.sel + n))
        elif self._lists_rows():
            rows = self.rows()
            if rows:
                self.sel = max(0, min(len(rows) - 1, self.sel + n))
        if self.sel != was and not self.is_slider():
            self._list_look().moved()
            self._tell_move()
        self.screen.invalidate()

    def switch(self, n: int) -> None:
        """The next tab."""
        tabs = self.tabs()
        if len(tabs) < 2 or not self._lists_rows() or self.is_slider():
            return
        self.tab = (self.tab + n) % len(tabs)
        self.sel, self.off = 0, 0
        if self.filter.text:
            self._quiet_reset(self.filter)
        self._list_look().moved()
        self._tell_move()
        self.screen.invalidate()

    def step(self, n: int) -> None:
        """← and →: the highlighted row's value, one step."""
        if self.is_slider():
            self.move(n)
            return
        if not self._lists_rows():
            return
        row = self.current()
        if row is None or row.off:
            self._say_off(row)
            return
        if row.dial is not None:
            self._step_dial(row, n)
            return
        if row.kind in (PICK, ACTION):
            if n > 0 and row.page is not None:
                self._open_page(row)
            return
        cur = row.value()
        if row.kind == TOGGLE:
            self.change(row, not bool(cur))
        elif row.kind == CHOICE and len(row.values) > LONG:
            # A long list is opened, never stepped: each step is a
            # command sent, and walking a hundred models to the one
            # wanted would send a hundred.
            self._open_sub(row)
        elif row.kind in (CHOICE, NUMBER):
            vals = self._steps(row, cur)
            if not vals:
                return
            if cur in vals:
                i = (vals.index(cur) + n) % len(vals)
            else:
                i = 0 if n > 0 else len(vals) - 1
            self.change(row, vals[i])

    def _step_dial(self, row: Row, n: int) -> None:
        dial = row.dial
        try:
            vals = list(dial.values())
            cur = dial.get()
        except Exception:  # noqa: BLE001
            return
        if not vals:
            return
        if cur in vals:
            i = max(0, min(len(vals) - 1, vals.index(cur) + n))
        else:
            i = 0 if n > 0 else len(vals) - 1
        if vals[i] == cur:
            return
        try:
            line = dial.line(vals[i])
        except Exception:  # noqa: BLE001
            return
        if line:
            self._send(row, line, closes=False)

    def space(self) -> bool:
        """Space with nothing typed: a toggle flips and a choice steps."""
        if self.is_slider():
            return True
        if self.filter.text or not self._lists_rows():
            return False
        row = self.current()
        if row is None:
            return True
        if row.kind in (TOGGLE, CHOICE, NUMBER):
            self.step(1)
        return True

    def enter(self) -> None:
        """Enter opens what is behind a row and makes a row that is itself the
        choice."""
        if self.is_slider():
            # The highlighted level, through its row's line and the
            # slider closes whether or not that moved anything:
            # Enter on the level in force is a yes to it.
            row = self.current()
            if row is not None:
                self.change(row, row.key)
            if self.is_open:
                self.close()
            return
        if self.sub is not None:
            self._pick_item()
            return
        if not self._lists_rows():
            return
        row = self.current()
        if row is None:
            return
        if row.off:
            self._say_off(row)
            return
        if row.key == BACK and row.line is None:
            self.pop()
            return
        if row.run is not None:
            self._run(row)
            return
        makes = row.kind == PICK and row.line is not None
        if row.page is not None and not makes:
            self._open_page(row)
        elif row.kind == TOGGLE:
            self.change(row, not bool(row.value()))
        elif row.kind in (CHOICE, NUMBER):
            self._open_sub(row)
        elif row.kind == TEXT:
            self._begin_writein(row)
        elif row.acts:
            self._open_acts(row)
        else:
            self.change(row, row.key)

    def commit(self) -> None:
        """Enter on a field."""
        page = self.page
        if page is None or page.kind != FIELD:
            return
        comps = len(self._completions())
        rows = self.rows()
        under = page.sel - comps
        if 0 <= under < len(rows):
            self._run_under(rows[under])
            return
        field = page.field
        row = page.row
        text = self.entry.text
        if row is None and field is not None:
            if not text.strip() and not field.empty:
                return
        check = (
            row.check if row is not None else (field.check if field else None)
        )
        key = self._field_key()
        if check is not None:
            try:
                value = check(text)
            except (ValueError, TypeError) as e:
                self.error[key] = str(e) or "not a value it takes"
                self.screen.invalidate()
                return
            if row is None:
                # A field's check says yes or no; what goes is
                # the text.
                value = text
        else:
            value = text
        self.error.pop(key, None)
        if row is None:
            if field is None:
                return
            try:
                line = field.line(value)
            except Exception:  # noqa: BLE001
                return
            if line:
                self._send(
                    Row("_field", field.label, ACTION, closes=field.closes),
                    line,
                    closes=field.closes,
                )
            return
        self._end_writein()
        # A value written in from a row's values goes back past them
        # too.
        sub = self.sub
        if sub is not None and sub.row is row:
            self._end_sub()
        self.change(row, value)

    def _run_under(self, row: Row) -> None:
        """A row under a field, the way Enter runs one on a list."""
        if row.off:
            self._say_off(row)
            return
        if row.run is not None:
            self._run(row)
        elif row.page is not None:
            self._open_page(row)
        elif row.acts:
            self._open_acts(row)
        else:
            self.change(row, row.key)

    def _run(self, row: Row) -> None:
        """A row's own callable, in place of a line."""
        try:
            row.run()
        except Exception:  # noqa: BLE001
            self.receipts[row.key] = "could not do this"
        self.screen.invalidate()

    def soon(self, fn) -> None:
        self._on_loop(fn)

    def _say_off(self, row: Row | None) -> None:
        if row is not None and row.off:
            self.receipts[row.key] = row.off
            self.screen.invalidate()

    # -- a row's list and its write-in ---------------------------------

    def _steps(self, row: Row, cur: Any) -> list:
        vals = list(row.values)
        if row.kind == NUMBER and cur is not None and cur not in vals:
            # A value somebody wrote in joins the presets, so
            # stepping does not lose it.
            try:
                vals = sorted([*vals, cur])
            except TypeError:
                vals = [*vals, cur]
        return vals

    def _open_sub(self, row: Row) -> None:
        cur = row.value()
        vals = self._steps(row, cur)
        # The value in force and the default are drawn beside a value
        # (`dialog_look.item_lines`), not written into what is
        # searched.
        items = [(v, row.shown(v)) for v in vals]
        writein = row.kind in (NUMBER, CHOICE) and row.check is not None
        if writein:
            items.append((_UNSET, "write a value…"))
        page = Page(VALUES, row.label, row=row, items=items, writein=writein)
        self.push(page)
        if cur in vals:
            page.sel = vals.index(cur)

    def _open_acts(self, row: Row) -> None:
        items = [
            ((act[1], bool(act[2]) if len(act) > 2 else row.closes), act[0])
            for act in row.acts
        ]
        self.push(Page(ACTS, row.label, row=row, items=items))

    def _end_sub(self) -> None:
        if self.sub is not None:
            self.pop()

    def _pick_item(self) -> None:
        items = self.items()
        sub = self.sub
        if not items or sub is None:
            return
        value, _label = items[max(0, min(sub.sel, len(items) - 1))]
        if value is _UNSET:
            self._begin_writein(sub.row)
            return
        row = sub.row
        self._end_sub()
        if sub.kind == ACTS:
            fn, closes = value
            try:
                line = fn()
            except Exception:  # noqa: BLE001
                line = ""
            if line:
                self._send(row, line, closes=closes)
            return
        self.change(row, value)

    def _begin_writein(self, row: Row) -> None:
        v = row.value()
        text = "" if v is None else str(v)
        line = row.line or (lambda _v: "")
        self.push(
            Page(
                FIELD,
                row.label,
                row=row,
                about=row.said(),
                sel=-1,
                field=Field(
                    row.label,
                    line=lambda t, line=line: line(t),
                    placeholder=row.placeholder,
                    initial=text,
                    check=row.check,
                    complete=row.complete,
                ),
            )
        )

    def _end_writein(self) -> None:
        if self._kind() == FIELD and self.depth() > 1:
            self.pop()

    # -- a change ------------------------------------------------------

    def change(self, row: Row, value: Any) -> None:
        """Compose the row's line for `value` and send it."""
        if row.keep is not None:
            try:
                row.keep(value)
            except Exception:  # noqa: BLE001
                pass
            self.screen.invalidate()
            return
        if row.line is None:
            return
        old = row.value()
        if row.kind not in (PICK, ACTION) and value == old:
            return
        try:
            line = row.line(value)
        except Exception:  # noqa: BLE001
            return
        if not line:
            # A pick that ends the dialog and composes nothing is
            # the one already in force
            if row.kind == PICK and row.closes:
                self.close()
            return
        why = None
        if row.confirm is not None:
            try:
                why = row.confirm(old, value)
            except Exception:  # noqa: BLE001
                why = None
        if why:
            self._confirm(row, line, why)
            return
        self._send(row, line)

    def _send(self, row: Row, line: str, closes: bool | None = None) -> None:
        sc = self.screen
        queued = bool(getattr(sc, "busy", False)) and not row.live
        told = getattr(sc, "on_dialog_line", None)
        if callable(told):
            told(line)
        fn = getattr(sc, "on_submit", None)
        if callable(fn):
            fn(line)
        said = QUEUED if queued else ""
        if row.note is not None and not said:
            try:
                said = row.note() or ""
            except Exception:  # noqa: BLE001
                said = ""
        if said:
            self.receipts[row.key] = said
        else:
            self.receipts.pop(row.key, None)
        if row.closes if closes is None else closes:
            self.close()
            return
        sc.invalidate()

    def _confirm(self, row: Row, line: str, why: str) -> None:
        """Ask on the question card, on a thread of its own: the card blocks
        until it is answered, and this runs on the event loop."""
        from yvsai.core.ask import Option, Question

        q = Question(
            why,
            [
                Option(KEEP, "change nothing"),
                Option(CHANGE, line),
            ],
            header=row.label,
        )
        sc = self.screen
        if self._asking is not None:
            return
        self._asking = q

        def ask() -> None:
            try:
                got = sc.ask_question(q)
            except Exception:  # noqa: BLE001
                got = None
            finally:
                self._asking = None
            chosen = got[0][0] if got else []
            if chosen == [CHANGE] and self.is_open:
                self._on_loop(lambda: self._send(row, line))
            else:
                self.receipts[row.key] = KEPT
                sc.invalidate()

        threading.Thread(target=ask, daemon=True).start()

    def owns_card(self) -> bool:
        """Whether the question card up now is this dialog's own confirm."""
        q, up = self._asking, self.screen._ask
        return q is not None and up is not None and any(x is q for x in up)

    @contextlib.contextmanager
    def asking_secret(self):
        """Around a row's own ask for a secret, on the row's thread: the card
        it puts up is this dialog's, as its confirm is."""
        me = threading.get_ident()
        self._secret_askers.add(me)
        try:
            yield
        finally:
            self._secret_askers.discard(me)

    def owns_secret(self) -> bool:
        """Whether the secret card up now was put up by one of this dialog's
        own rows (`asking_secret`)."""
        up = getattr(self.screen, "_secret", None)
        if not isinstance(up, dict):
            return False
        return up.get("by") in self._secret_askers

    def keep_card(self) -> None:
        """Answer the dialog's own card "Keep it": Escape there."""
        sc = self.screen
        sc._resolve_ask([([KEEP], "") for _ in sc._ask or ()])

    # -- drawing -------------------------------------------------------

    def _room(self) -> int:
        """Rows the dialog may take: the terminal less the composer's four, a
        row of transcript, and whatever else stands in the same column."""
        sc = self.screen
        used = 5
        # Each height is asked only of a row that is showing
        for name, showing in (
            ("_ask_height", lambda: sc._ask is not None),
            ("_approval_height", lambda: sc._appr is not None),
            ("_aside_height", lambda: sc._aside is not None),
            ("_help_height", lambda: bool(sc._help)),
            ("_palette_height", lambda: bool(sc._palette_open())),
            ("_plan_height", lambda: True),
        ):
            fn = getattr(sc, name, None)
            try:
                if fn is not None and showing():
                    used += int(fn())
            except Exception:  # noqa: BLE001
                pass
        if getattr(sc, "_secret", None) is not None:
            used += 3
        try:
            h = sc.height()
        except Exception:  # noqa: BLE001
            h = 24
        return max(1, h - used)

    def collapsed(self) -> bool:
        """One row while a card is up or the terminal has no room for more."""
        return self._deciding() or self._room() < 5

    def _width(self) -> int:
        try:
            return max(28, self.screen.width())
        except Exception:  # noqa: BLE001
            return 80

    def _chrome(self) -> int:
        """Rows the frame takes round the list: the top rule, the tab row and
        the page's sentence where there are, the input row, the key line and
        the floor."""
        return 4 + (1 if self._tab_shown() else 0) + len(self._head_lines())

    def _list_rows(self) -> int:
        """Lines the list takes: what its rows need, up to the room left by the
        frame and the description."""
        room = max(1, self._room() - self._chrome() - self._desc_rows())
        kind = self._kind()
        if self.sub is not None:
            need = len(self.items())
        else:
            rows = self.rows()
            need, i = 0, 0
            if kind == FIELD:
                need = len(self._completions())
            elif kind == DETAIL:
                need = len(self._detail()) + (0 if rows else 1)
            while i < len(rows) and need <= room:
                need += L.height(rows, i, 0)
                i += 1
            if kind == FIELD:
                return min(need, room)
        return max(1, min(max(1, need), room))

    def _desc_rows(self) -> int:
        return len(self._description())

    def body_rows(self) -> int:
        if self.is_slider():
            return len(self._slider_lines()) + 1
        full = self._list_rows() + self._desc_rows() + 2
        if self._rise is None:
            return full
        # The floor and a line at least, so the frame is always whole.
        return max(2, -(-full * self._rise // RISE_FRAMES))

    # -- motion --------------------------------------------------------

    def _motion(self) -> bool:
        try:
            return bool(self.screen._motion_on())
        except Exception:  # noqa: BLE001
            return False

    def _list_look(self):
        """The slider's shimmer for a list's highlighted row: lit as the dialog
        opens and as the highlight moves, then still."""
        from yvsai.ui import slider as S

        lk = getattr(self, "_rows_look", None)
        if lk is None:

            def alive() -> bool:
                return bool(
                    self.is_open
                    and not self.is_slider()
                    and self.spec is lk._spec
                )

            lk = S.Look(self.screen, alive)
            self._rows_look = lk
        lk.later = self.later
        lk.bind(self.spec)
        return lk

    def _after(self, delay: float, fn) -> bool:
        return self._list_look()._after(delay, fn)

    def _risen(self, spec) -> None:
        """One frame of the rise; the last makes the dialog whole and schedules
        nothing."""
        if self.spec is not spec or self._rise is None:
            return
        self._rise += 1
        if self._rise >= RISE_FRAMES:
            self._rise = None
        elif not self._after(RISE_FRAME, lambda: self._risen(spec)):
            self._rise = None
        self.screen.invalidate()

    def _build(self):
        collapsed = Condition(self.collapsed)
        writing = Condition(lambda: self._kind() == FIELD)
        top = Window(
            FormattedTextControl(self._top),
            height=D.exact(1),
            dont_extend_height=True,
            style="class:appr",
        )
        tabs = Window(
            FormattedTextControl(self._tabs_line),
            height=D.exact(1),
            dont_extend_height=True,
            style="class:appr",
        )
        head = Window(
            FormattedTextControl(self._head),
            height=lambda: D.exact(max(1, len(self._head_lines()))),
            dont_extend_height=True,
            style="class:appr",
        )
        lead = Window(
            FormattedTextControl(self._lead),
            width=lambda: D.exact(_cells(self._lead_text())),
            height=D.exact(1),
            style="class:appr",
        )
        tail = Window(
            FormattedTextControl(self._tail),
            width=lambda: D.exact(self._tail_width()),
            height=D.exact(1),
            style="class:appr",
        )
        inputs = VSplit(
            [
                lead,
                ConditionalContainer(self.filter_window, filter=~writing),
                ConditionalContainer(self.entry_window, filter=writing),
                tail,
            ],
            height=D.exact(1),
        )
        body = Window(
            FormattedTextControl(self._body),
            height=lambda: D.exact(self.body_rows()),
            dont_extend_height=True,
            style="class:appr",
        )
        return HSplit(
            [
                ConditionalContainer(top, filter=~collapsed),
                ConditionalContainer(
                    tabs, filter=~collapsed & Condition(self._tab_shown)
                ),
                ConditionalContainer(
                    head,
                    filter=~collapsed
                    & Condition(lambda: bool(self._head_lines())),
                ),
                inputs,
                ConditionalContainer(body, filter=~collapsed),
            ]
        )

    def _subtitle(self) -> str:
        """What the top rule says after the title: the level in force on a
        slider, the page's own words elsewhere."""
        if self.is_slider():
            now = self._in_force()
            return f"now {one_line(now.label)}" if now is not None else ""
        page = self.page
        return one_line(page.subtitle) if page is not None else ""

    def _crumbs(self) -> list[str]:
        """The way down, once there is one: `Settings › Mode`."""
        if self.spec is None or self.depth() < 2:
            return []
        return [self.spec.title, *(p.title for p in self.stack[1:])]

    def _top(self):
        spec = self.spec
        if spec is None:
            return []
        return L.top_rule(
            spec.title,
            self._subtitle(),
            self._crumbs(),
            self._width(),
            getattr(self.screen, "_rim", None),
        )

    def _tab_shown(self) -> bool:
        return (
            self.spec is not None
            and not self.is_slider()
            and self._lists_rows()
            and len(self.tabs()) > 1
        )

    def _tabs_line(self):
        if not self._tab_shown():
            return []
        inner = self._width() - 4
        # A search reads every tab, so none is the one you are on.
        active = -1 if self.filter.text.strip() else self.tab
        frags = L.tab_row([n for n, _r in self.tabs()], active, inner)
        return self._framed(frags, inner)

    def _head_lines(self) -> list[list[tuple[str, str]]]:
        """What stands between the tabs and the input row: a page lower down
        says what it is for, where it says so; a field says what it is for and
        then its label."""
        page = self.page
        if self.spec is None or page is None or self.is_slider():
            return []
        inner = self._width() - 4
        if page.kind == FIELD:
            out = [[(L.DESC, ln)] for ln in L.sentence(page.about, inner)]
            label = page.field.label if page.field is not None else ""
            if one_line(label):
                out.append(
                    [("class:picker.fact", _crop(one_line(label), inner))]
                )
            return out
        if self.depth() > 1 and page.kind == LIST and one_line(page.about):
            return [[(L.DESC, _crop(one_line(page.about), inner))]]
        return []

    def _head(self):
        inner = self._width() - 4
        out: list[tuple[str, str]] = []
        for i, line in enumerate(self._head_lines()):
            if i:
                out.append(("", "\n"))
            out.extend(self._framed(line, inner))
        return out

    def _search_shown(self) -> bool:
        """The search box: always on the root's list."""
        if self.filter.text:
            return True
        kind = self._kind()
        if kind not in (LIST, VALUES):
            return False
        if self.depth() <= 1:
            # A root of a few rows on one tab draws none: "⌕
            # Search…" over two or three rows is a box for nothing
            # (the trust card, /mode).
            tabs = self.tabs()
            return len(tabs) > 1 or sum(len(r) for _n, r in tabs) > SHORT
        if kind == VALUES:
            return len(self.items()) > LONG
        return sum(len(rows) for _n, rows in self.tabs()) > LONG

    def _hint(self) -> str:
        """What the empty field says goes in it."""
        page = self.page
        if page is None or page.kind != FIELD or page.field is None:
            return ""
        return one_line(page.field.placeholder)

    def _field_key(self) -> str:
        page = self.page
        return page.row.key if page is not None and page.row else "_field"

    def _completions(self) -> list[tuple[str, str]]:
        """The field's completions for what is in it, asked once per text: a
        frame reads them, and a completer may read the disk."""
        page = self.page
        if page is None or page.kind != FIELD or page.field is None:
            return []
        fn = page.field.complete
        if fn is None:
            return []
        key = (id(page), self.entry.text)
        if key == self._comp_key:
            return self._comps
        try:
            got = list(fn(self.entry.text) or [])
        except Exception:  # noqa: BLE001
            got = []
        out = []
        for item in got[:COMPLETIONS]:
            if isinstance(item, (tuple, list)):
                text = str(item[0]) if item else ""
                what = str(item[1]) if len(item) > 1 else ""
            else:
                text, what = str(item), ""
            if text:
                out.append((text, what))
        self._comp_key, self._comps = key, out
        return out

    def _typed(self, _buf=None) -> None:
        """Typing in a field puts the highlight on its first completion, or
        back on the field where there is none."""
        page = self.page
        if page is not None and page.kind == FIELD and not self._restoring:
            page.sel = 0 if self._completions() else -1
            page.off = 0
        self.screen.invalidate()

    def _detail(self) -> list[list[tuple[str, str]]]:
        """A detail page's words, drawn once per width while it is up."""
        page = self.page
        if page is None or page.kind != DETAIL:
            return []
        inner = self._width() - 4
        key = (id(page), inner)
        if key != self._detail_key:
            self._detail_key = key
            self._detail_lines = L.detail_lines(page, inner)
        return self._detail_lines

    def scrolls(self) -> bool:
        """Is a DETAIL page's text cut, so that PgUp and PgDn read it?"""
        return self._kind() == DETAIL and self._detail_cut

    def scroll(self, sign: int) -> None:
        page = self.page
        if page is None or page.kind != DETAIL:
            return
        page.top = max(0, page.top + sign * self._detail_step)
        self.screen.invalidate()

    def field_move(self, n: int) -> None:
        """↑ and ↓ on a field: through its completions and the rows under it,
        and back up to the field."""
        page = self.page
        if page is None or page.kind != FIELD:
            return
        below = len(self._completions()) + len(self.rows())
        page.sel = max(-1, min(page.sel + n, below - 1))
        self.screen.invalidate()

    def take(self) -> None:
        """Tab on a field: the highlighted completion into it."""
        page = self.page
        comps = self._completions()
        if page is None or not comps:
            return
        i = page.sel if 0 <= page.sel < len(comps) else 0
        text = comps[i][0]
        self.entry.text = text
        self.entry.cursor_position = len(text)
        self.screen.invalidate()

    def keys(self) -> list[tuple[str, str]]:
        """What each key does here and now: the panel's key line, and the
        status line's words (`Screen._footer_words`)."""
        page = self.page
        kind = page.kind if page is not None else LIST
        row = self.current() if kind in (LIST, DETAIL) else None
        complete = bool(
            page is not None
            and page.field is not None
            and page.field.complete is not None
        )
        out = L.keys_for(
            kind,
            row,
            depth=self.depth(),
            searching=kind != FIELD and bool(self.filter.text.strip()),
            tabs=len(self.tabs()),
            complete=complete,
        )
        if self.scrolls():
            out.insert(max(0, len(out) - 1), ("PgUp/PgDn", "to scroll"))
        return out

    @staticmethod
    def _framed(frags, inner: int) -> list[tuple[str, str]]:
        used = sum(_cells(t) for _s, t in frags)
        return [
            ("class:rule", "│ "),
            *frags,
            ("", " " * max(0, inner - used)),
            ("class:rule", " │"),
        ]

    def _placeholder(self) -> str:
        """What the empty search box says it searches."""
        spec, page = self.spec, self.page
        if spec is None or page is None or self.is_slider():
            return ""
        if not self._search_shown():
            return ""
        if page.kind == VALUES:
            return "Search values…"
        if page.kind != LIST:
            return ""
        if self.depth() == 1 and spec.placeholder:
            return one_line(spec.placeholder)
        return "Search…"

    def _lead_text(self) -> str:
        if self.is_slider():
            if not self.collapsed():
                return "│ "
            row = self.current()
            level = f" · {one_line(row.label)}" if row is not None else ""
            return f"│ {_crop(one_line(self.spec.title), 16)}{level} "
        title = _crop(one_line(self.spec.title), 16) if self.spec else ""
        mark = "❯" if self._kind() == FIELD else "⌕"
        if self.collapsed() and self.spec is not None:
            return f"│ {title} {mark} "
        if self._kind() == FIELD or self._search_shown():
            return f"│ {mark} "
        return "│ "

    def _lead(self):
        # Re-asserted on the loop, during a render. The open-time move
        # is marshalled from a command's thread and can land before it.
        if self._want_focus:
            self._grab()
        if self.collapsed():
            style = "class:picker.label.on"
        elif self._kind() == FIELD:
            on_field = self.page is not None and self.page.sel < 0
            style = "class:picker.ptr" if on_field else "class:picker.desc"
        else:
            style = "class:picker.desc"
        return [("class:rule", "│ "), (style, self._lead_text()[2:])]

    def _tail_text(self) -> str:
        if self.spec is None or self.is_slider():
            return ""
        if self._kind() == FIELD:
            err = self.error.get(self._field_key(), "")
            return f"✗ {one_line(err)}" if err else ""
        if not self.filter.text.strip():
            return ""
        if self.sub is not None:
            n, of = len(self.items()), len(self.sub.items)
        else:
            n = len(self.rows())
            of = sum(len(r) for _t, r in self.tabs())
        return f"{n} of {of}"

    def _tail(self):
        room = max(0, self._width() // 2)
        text = _crop(self._tail_text(), room)
        return [("class:picker.desc", f" {text}"), ("class:rule", " │")]

    def _tail_width(self) -> int:
        return sum(_cells(t) for _s, t in self._tail())

    def _description(self) -> list[str]:
        if self.spec is None or self.collapsed() or self._kind() == FIELD:
            return []
        if self.sub is not None:
            row = self.sub.row
            text = row.said() or self.spec.about
        else:
            row = self.current()
            text = (row.said() if row else "") or self.spec.about
        if row is not None and row.off:
            text = f"{row.off}. {text}".strip()
        if not one_line(text):
            return []
        return L.sentence(text, self._width() - 4, DESC_ROWS)

    def _list_lines(self, n: int, inner: int) -> list[list[tuple[str, str]]]:
        """The list's lines in view."""
        query = self.filter.text.strip()
        sub = self.sub
        kind = self._kind()
        if kind == FIELD:
            return self._field_lines(n, inner)
        if sub is not None:
            items = self.items()
            if not items:
                return [[(L.DESC, self._empty(query))]]
            sel = max(0, min(sub.sel, len(items) - 1))
            self.off, _last = L.window(items, sel, self.off, n, L.one)
            current = _UNSET
            if sub.kind == VALUES and sub.row is not None:
                current = sub.row.value()
            default = _UNSET
            if (
                sub.kind == VALUES
                and sub.row is not None
                and sub.row.has_default()
            ):
                default = sub.row.default
            return L.item_lines(
                items,
                sel,
                self.off,
                n,
                inner,
                current=current,
                default=default,
                unset=_UNSET,
                look=self._list_look(),
            )
        rows = self.rows()
        static: list[list[tuple[str, str]]] = []
        self._detail_cut = False
        if kind == DETAIL:
            # The page's words first, never so many that the
            # actions under them lose their room.
            full = self._detail()
            acts = sum(L.height(rows, i, 0) for i in range(len(rows)))
            keep = max(0, n - min(max(1, acts), max(3, n // 2)))
            page = self.page
            if len(full) > keep >= 2 and page is not None:
                view = keep - 1
                page.top = max(0, min(page.top, len(full) - view))
                self._detail_step = max(1, view - 1)
                self._detail_cut = True
                below = len(full) - page.top - view
                said = (
                    f"  ↓ {below} more lines · PgDn to read on"
                    if below > 0
                    else "  ↑ PgUp to go back up"
                )
                static = [
                    *full[page.top : page.top + view],
                    [(L.DESC, L.crop(said, inner))],
                ]
            else:
                static = full[:keep]
            n -= len(static)
        if not rows:
            return [*static, [(L.DESC, self._empty(query))]]
        sel = max(0, min(self.sel, len(rows) - 1))
        self.off, _last = L.window(rows, sel, self.off, n)
        return static + L.row_lines(
            rows,
            sel,
            self.off,
            n,
            inner,
            receipts=self.receipts,
            errors=self.error,
            label_cells=self._label_cells,
            look=self._list_look(),
        )

    def _field_lines(self, n: int, inner: int) -> list[list[tuple[str, str]]]:
        """Under a field: its completions, then its rows, one highlight over
        both (`-1` is the field itself)."""
        page = self.page
        comps = self._completions()
        rows = self.rows()
        sel = page.sel if page is not None else -1
        out = L.completion_lines(comps, sel, 0, n, inner)
        left = n - len(out)
        if rows and left > 0:
            here = sel - len(comps)
            off = 0
            if here >= 0:
                off, _last = L.window(rows, here, page.off, left)
                page.off = off
            out += L.row_lines(
                rows,
                here,
                off,
                left,
                inner,
                receipts=self.receipts,
                errors=self.error,
                label_cells=self._label_cells,
                look=self._list_look(),
            )
        return out[:n]

    def _empty(self, query: str) -> str:
        if query:
            return "  " + L.nothing(self._placeholder(), query)
        return "  Nothing here yet"

    def _body(self):
        if self.spec is None:
            return []
        if self.is_slider():
            return self._slider_body()
        cols = self._width()
        inner = cols - 4
        out: list[tuple[str, str]] = []

        def put(frags) -> None:
            out.extend(self._framed(frags, inner))
            out.append(("", "\n"))

        n = self._list_rows()
        lines = self._list_lines(n, inner)[:n]
        body = list(lines) + [[] for _ in range(n - len(lines))]
        body += [[(L.DESC, ln)] for ln in self._description()]
        body.append([("class:picker.keys", L.key_line(self.keys(), inner))])
        if self._rise is not None:
            # Rising: the top of it, and the floor under that.
            body = body[: max(1, self.body_rows() - 1)]
        for frags in body:
            put(frags)
        out.append(("class:card.shade", "└" + "─" * (cols - 2) + "┘"))
        return out

    # -- a slider ------------------------------------------------------

    def _in_force(self) -> Row | None:
        """The row whose value is in force now, if any says so."""
        for r in self.rows():
            if r.get is not None and r.value():
                return r
        return None

    def _side(self, width: int) -> tuple[int, list]:
        """The slider's right-hand column: its width and its rows."""
        spec = self.spec
        if spec is None or spec.side is None:
            return 0, []
        w = max(1, min(int(spec.side_width or 0) or 20, width))
        try:
            rows = list(spec.side(w) or [])
        except Exception:  # noqa: BLE001
            return 0, []
        return w, rows

    def _slider_lines(self) -> list[list[tuple[str, str]]]:
        """The slider's rows inside the frame, as fragments, blank rows going
        first where the room is short."""
        from yvsai.ui import slider as S

        spec = self.spec
        if spec is None:
            return []
        inner = self._width() - 4
        side_w, side_rows = self._side(inner)
        rows = self.rows()
        blank: list[tuple[str, str]] = []
        lines: list[list[tuple[str, str]]] = []
        sel = max(0, min(self.sel, len(rows) - 1)) if rows else 0
        labels = [one_line(r.label) for r in rows]
        # Beside the slider while the levels fit whole with both ends
        # in what is left of the row, stacked under it otherwise.
        beside = False
        if side_w and rows:
            _r, _n, shown = S.lay(labels, sel, inner - side_w - 2)
            beside = shown == labels and "".join(t for _c, t in _r).startswith(
                S.ENDS[0]
            )
        left = inner - side_w - 2 if beside else inner
        if rows:
            rule, names, _shown = S.lay(labels, sel, left, look=S.look(self))
            lines += [rule, names]
            under = ""
            if spec.under is not None:
                try:
                    under = one_line(spec.under() or "")
                except Exception:  # noqa: BLE001
                    under = ""
            if under:
                lines.append([("class:status.warn", _crop(under, left))])
            lines.append(blank)
            text = " ".join(x for x in (rows[sel].said(), spec.note) if x)
        else:
            text = spec.about
        for ln in self._wrap(one_line(text or spec.about), left):
            lines.append([("class:card.note", ln)])
        lines.append(blank)
        if side_rows and not beside:
            lines += [list(r) for r in side_rows]
            lines.append(blank)
        keys = S.keys_line(left, spec.use, inert=not rows)
        lines.append([("class:card.note", keys)])
        # The room it has, less the input row and the floor
        room = max(1, self._room() - 2)
        while len(lines) > room and blank in lines:
            lines.remove(blank)
        while len(lines) > room and len(lines) > 3:
            del lines[-2]
        lines = lines[:room]
        if beside:
            out = []
            for i, frags in enumerate(lines):
                if i < len(side_rows):
                    used = sum(_cells(t) for _c, t in frags)
                    frags = [
                        *frags,
                        ("", " " * max(0, left - used) + "  "),
                        *side_rows[i],
                    ]
                out.append(frags)
            lines = out
        return lines

    @staticmethod
    def _wrap(text: str, inner: int) -> list[str]:
        """`text` in up to `DESC_ROWS` rows of `inner` cells, the last ending
        in an ellipsis where something was cut."""
        out: list[str] = []
        line = ""
        words = text.split()
        for i, w in enumerate(words):
            nxt = w if not line else f"{line} {w}"
            if _cells(nxt) <= inner:
                line = nxt
                continue
            out.append(line)
            line = w
            if len(out) == DESC_ROWS:
                out[-1] = _crop(out[-1] + " " + " ".join(words[i:]), inner)
                return out
        if line:
            out.append(line)
        return [_crop(ln, inner) for ln in out[:DESC_ROWS]]

    def _slider_body(self):
        cols = self._width()
        inner = cols - 4
        out: list[tuple[str, str]] = []
        for frags in self._slider_lines():
            used = sum(_cells(t) for _c, t in frags)
            out.append(("class:rule", "│ "))
            out.extend(frags)
            if used < inner:
                out.append(("", " " * (inner - used)))
            out.extend([("class:rule", " │"), ("", "\n")])
        out.append(("class:card.shade", "└" + "─" * (cols - 2) + "┘"))
        return out

    # -- keys, bound by Screen._keys -----------------------------------

    def bind(self, kb, deciding) -> None:
        """The dialog's keys, registered last and eager so they win over every
        binding written for the composer (`matches[-1]`), and only while the
        dialog has the keyboard and no card is in front of it."""
        listing = Condition(self.focused) & ~deciding
        writing = Condition(self.writing) & ~deciding
        either = listing | writing

        @kb.add("up", filter=listing, eager=True)
        def _(event):
            self.move(-1)

        @kb.add("down", filter=listing, eager=True)
        def _(event):
            self.move(1)

        @kb.add("left", filter=listing, eager=True)
        def _(event):
            self.step(-1)

        @kb.add("right", filter=listing, eager=True)
        def _(event):
            self.step(1)

        @kb.add("tab", filter=listing, eager=True)
        def _(event):
            # A slider has one tab; its Tab is its column's switch.
            spec = self.spec
            if self.is_slider():
                if spec is not None and spec.on_tab is not None:
                    try:
                        spec.on_tab()
                    except Exception:  # noqa: BLE001
                        pass
                    self.screen.invalidate()
                return
            self.switch(1)

        @kb.add("s-tab", filter=either, eager=True)
        def _(event):
            if self.focused():
                self.switch(-1)

        @kb.add("enter", filter=listing, eager=True)
        def _(event):
            self.enter()

        @kb.add("enter", filter=writing, eager=True)
        def _(event):
            self.commit()

        @kb.add("up", filter=writing, eager=True)
        def _(event):
            self.field_move(-1)

        @kb.add("down", filter=writing, eager=True)
        def _(event):
            self.field_move(1)

        # Tab takes the highlighted completion; with none it is
        # nothing, never a tab character in a one-line field.
        @kb.add("tab", filter=writing, eager=True)
        def _(event):
            self.take()

        @kb.add(" ", filter=listing, eager=True)
        def _(event):
            if not self.space():
                event.current_buffer.insert_text(" ")

        # Text in the filter, not the `?` overlay over it.
        @kb.add("?", filter=either, eager=True)
        def _(event):
            if not self.is_slider():
                event.current_buffer.insert_text("?")

        # Under a slider nothing typed means anything, and the filter
        # is read-only: a letter would ring the bell, so it is taken
        # here.
        @kb.add(Keys.Any, filter=listing & Condition(self.is_slider))
        def _(event):
            pass

        reading = listing & Condition(self.scrolls)

        @kb.add("pagedown", filter=reading, eager=True)
        def _(event):
            self.scroll(1)

        @kb.add("pageup", filter=reading, eager=True)
        def _(event):
            self.scroll(-1)

        # Nothing: the composer's keys, none of them the dialog's. ^D
        # with an empty filter would have quit the program.
        @kb.add("c-d", filter=either, eager=True)
        @kb.add("c-f", filter=either, eager=True)
        @kb.add("c-p", filter=either, eager=True)
        def _(event):
            pass
