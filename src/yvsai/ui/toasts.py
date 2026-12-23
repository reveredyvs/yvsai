"""Toasts: notices that rise in the corner and sink back."""

from __future__ import annotations

import threading
import unicodedata
from dataclasses import dataclass, field

from prompt_toolkit.layout.containers import Container, Float
from prompt_toolkit.layout.dimension import Dimension as D
from prompt_toolkit.layout.screen import Char

# Seconds a sinking toast rests before it goes.
LINGER = 6.0
# The rise and the sink: STEPS frames, STEP seconds apart.
STEP = 0.05
STEPS = 3
SHOWN = 3
# The toast's cells, the transcript allowing.
WIDTH = 36
# Body rows a toast may take before its text is cut.
BODY_ROWS = 3


@dataclass
class Toast:
    mark: str
    title: str
    lines: list[str]
    tone: str = "note"  # "ok", "bad", "note", "peer"
    stays: bool = False
    key: str = ""
    peer: str = ""
    # Rows below its resting place: >0 while it rises and while it sinks.
    lift: int = 0
    # Drawn in the ghost colour, half there: while it moves.
    faint: bool = False
    sinking: bool = False
    hint: str = ""
    born: int = field(default=0)


def _flat(text: str) -> str:
    """One line of somebody else's text, with nothing in it the corner's cells
    and the terminal would count differently."""
    out = []
    for ch in unicodedata.normalize("NFC", str(text)):
        if ch in "\n\r\t":
            out.append(" ")
        elif unicodedata.category(ch) in ("Cc", "Cf"):
            continue
        elif "︀" <= ch <= "️":
            continue
        else:
            out.append(ch)
    return " ".join("".join(out).split())


def _cells(text: str) -> int:
    from yvsai.ui.render import visible_len

    return visible_len(text)


def _fit(text: str, cells: int) -> str:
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


def _wrap(text: str, cells: int, rows: int) -> list[str]:
    from yvsai.ui.sidebar import _wrap as wrap

    return wrap(text, cells, rows)


class Toasts:
    """The corner's toasts, and the one Float that draws them."""

    def __init__(self, later=None) -> None:
        self.screen = None
        self.items: list[Toast] = []
        self._lock = threading.Lock()
        self._born = 0
        # A test hands in its own scheduler; the program uses the loop.
        self._later_fn = later
        self._waiting: list[tuple[float, object]] = []
        self.float = Float(
            content=_Stack(self),
            top=1,
            right=0,
            width=self._float_width,
            height=self._float_height,
        )

    def attach(self, screen) -> None:
        self.screen = screen
        screen.toasts = self

    # -- what the screen asks ------------------------------------------------

    def standing(self) -> Toast | None:
        with self._lock:
            return next(
                (t for t in self.items if t.stays and not t.sinking), None
            )

    def dismiss(self) -> bool:
        """Send the standing toast on its way."""
        t = self.standing()
        if t is None:
            return False
        self._sink(t)
        return True

    def drop(self, toast: Toast) -> None:
        """A click on a toast: that one on its way, whatever it is."""
        with self._lock:
            here = toast in self.items
        if here:
            self._sink(toast)

    def reply(self, buffer) -> bool:
        """`c-g`: a line to this terminal's model, addressed to the peer, in
        front of whatever is being typed."""
        t = self.standing()
        if t is None or not t.peer:
            return False
        head = f"tell {t.peer}: "
        rest = buffer.text
        buffer.text = head + rest
        buffer.cursor_position = len(head)
        self._sink(t)
        return True

    # -- arriving -------------------------------------------------------------

    def push(
        self,
        mark: str,
        title: str,
        lines: list[str] | tuple[str, ...] = (),
        tone: str = "note",
        stays: bool = False,
        key: str = "",
        peer: str = "",
        hint: str = "",
    ) -> None:
        """A notice for the corner, from any thread."""
        toast = Toast(
            mark=_flat(mark)[:2] or "·",
            title=_flat(title),
            lines=[_flat(x) for x in lines if _flat(x)],
            tone=tone,
            stays=stays,
            key=key,
            peer=_flat(peer),
            hint=hint,
        )
        loop = self._loop()
        if loop is not None and self._later_fn is None:
            try:
                loop.call_soon_threadsafe(self._arrive, toast)
                return
            except RuntimeError:  # a loop shutting down
                pass
        self._arrive(toast)

    def _arrive(self, toast: Toast) -> None:
        moving = self._moving()
        with self._lock:
            self._born += 1
            toast.born = self._born
            same = next(
                (t for t in self.items if toast.key and t.key == toast.key),
                None,
            )
            if same is not None:
                # The same sender again: the newest words, in
                # its place, and its time starts again.
                same.lines, same.title = toast.lines, toast.title
                same.sinking, same.lift, same.faint = False, 0, False
                same.born = toast.born
                toast = same
                fresh = False
            else:
                self.items.append(toast)
                fresh = True
            # Too many: the oldest that would sink anyway goes now.
            while len(self.items) > SHOWN:
                old = next((t for t in self.items if not t.stays), None)
                if old is None or old is toast:
                    break
                self.items.remove(old)
        self._install()
        born = toast.born
        if fresh and moving:
            toast.lift, toast.faint = STEPS - 1, True
            for k in range(1, STEPS):
                self._later(STEP * k, self._step, toast, STEPS - 1 - k, born)
        if not toast.stays:
            self._later(LINGER, self._expire, toast, born)
        self._invalidate()

    def _step(self, toast: Toast, lift: int, born: int) -> None:
        if toast.born != born:
            return
        toast.lift = lift
        toast.faint = lift > 0
        self._invalidate()

    def _expire(self, toast: Toast, born: int) -> None:
        if toast.born == born:
            self._sink(toast)

    def _sink(self, toast: Toast) -> None:
        if toast.sinking:
            return
        toast.sinking = True
        born = toast.born
        if not self._moving():
            self._gone(toast, born)
            return
        toast.faint = True
        for k in range(1, STEPS):
            self._later(STEP * k, self._step_down, toast, k, born)
        self._later(STEP * STEPS, self._gone, toast, born)

    def _step_down(self, toast: Toast, lift: int, born: int) -> None:
        if toast.born != born or not toast.sinking:
            return
        toast.lift = lift
        self._invalidate()

    def _gone(self, toast: Toast, born: int) -> None:
        with self._lock:
            if toast.born != born or not toast.sinking:
                return
            if toast in self.items:
                self.items.remove(toast)
            empty = not self.items
        if empty:
            self._uninstall()
        self._invalidate()

    # -- the float --------------------------------------------------------------

    def _install(self) -> None:
        sc = self.screen
        if sc is not None and self.float not in sc.floats:
            sc.floats.append(self.float)

    def _uninstall(self) -> None:
        sc = self.screen
        if sc is not None and self.float in sc.floats:
            sc.floats.remove(self.float)

    def toast_width(self) -> int:
        body = self._body_cols()
        return max(12, min(WIDTH, body - 4))

    def _body_cols(self) -> int:
        sc = self.screen
        try:
            return int(sc.body_width())
        except Exception:  # noqa: BLE001
            return 80

    def _side_cols(self) -> int:
        sc = self.screen
        try:
            return max(0, int(sc.width()) - int(sc.body_width()))
        except Exception:  # noqa: BLE001
            return 0

    def _float_width(self) -> int:
        # The toast and, to its right, the side column it must not
        # cover
        return self.toast_width() + 1 + self._side_cols()

    def _float_height(self) -> int:
        with self._lock:
            items = list(self.items)
        want = sum(len(self.rows(t)) + t.lift for t in items)
        return max(1, min(want, self._bottom() - 1))

    def _bottom(self) -> int:
        """The row below the transcript's window: the corner is the
        transcript's, and nothing under it may be covered."""
        rows = self._screen_rows() - 4
        sc = self.screen
        info = getattr(getattr(sc, "body", None), "render_info", None)
        if info is not None:
            rows = min(rows, info.window_height)
        return max(1, rows)

    def _screen_rows(self) -> int:
        sc = self.screen
        try:
            return int(sc.height())
        except Exception:  # noqa: BLE001
            return 24

    def rows(self, t: Toast) -> list[list[tuple[str, str]]]:
        """One toast as rows of (role, text): its rim, its body, its floor."""
        w = self.toast_width()
        inner = w - 4
        title = _fit(f"{t.mark} {t.title}", max(1, w - 6))
        fill = max(0, w - 4 - _cells(title) - 1)
        top = [
            ("rim", "◤━ "),
            (t.tone, title),
            ("rim", " " + "━" * fill + "◥"),
        ]
        body: list[list[tuple[str, str]]] = []
        for ln in t.lines:
            room = BODY_ROWS - len(body)
            if room <= 0:
                break
            for piece in _wrap(ln, inner, room):
                body.append([("text", f"  {piece}")])
        hint = t.hint or ("^G reply · esc dismiss" if t.stays else "")
        if hint:
            body.append([("muted", f"  {_fit(hint, inner)}")])
        floor = [("shade", "◣" + "━" * max(0, w - 2) + "◢")]
        return [top, *body, floor]

    # -- the clock ----------------------------------------------------------------

    def _moving(self) -> bool:
        sc = self.screen
        try:
            return bool(sc is not None and sc._motion_on())
        except Exception:  # noqa: BLE001
            return False

    def _loop(self):
        sc = self.screen
        try:
            loop = sc.app.loop if sc is not None else None
        except Exception:  # noqa: BLE001
            return None
        if loop is None or loop.is_closed():
            return None
        return loop

    def _later(self, delay: float, fn, *args) -> None:
        if self._later_fn is not None:
            self._later_fn(delay, fn, *args)
            return
        loop = self._loop()
        if loop is None:
            # No loop yet (boot): asked again on the first frame
            # drawn after it runs, which is the stack's
            # write_to_screen.
            self._waiting.append((delay, (fn, args)))
            return
        try:
            loop.call_soon_threadsafe(
                lambda: loop.call_later(delay, fn, *args)
            )
        except RuntimeError:
            pass

    def _flush_waiting(self) -> None:
        if not self._waiting or self._loop() is None:
            return
        waiting, self._waiting = self._waiting, []
        for delay, (fn, args) in waiting:
            self._later(delay, fn, *args)

    def _invalidate(self) -> None:
        sc = self.screen
        if sc is not None:
            try:
                sc.invalidate()
            except Exception:  # noqa: BLE001
                pass


class _Stack(Container):
    """The toasts, one under another, written straight into the screen so the
    empty part of each line can show the transcript through it."""

    def __init__(self, toasts: Toasts) -> None:
        self.toasts = toasts
        # The toast a press landed on, so a release elsewhere is a
        # drag.
        self._down: Toast | None = None

    def reset(self) -> None:
        pass

    def preferred_width(self, max_available_width: int) -> D:
        return D.exact(min(max_available_width, self.toasts._float_width()))

    def preferred_height(self, width: int, max_available_height: int) -> D:
        return D.exact(min(max_available_height, self.toasts._float_height()))

    def get_children(self) -> list:
        return []

    def _mouse(self, toast: Toast, under):
        """The handler for a toast's cells: a click sends it on its way, the
        wheel goes to what is under it, and nothing else does anything."""
        from prompt_toolkit.mouse_events import MouseButton, MouseEventType

        def handle(event):
            kind = event.event_type
            if kind in (MouseEventType.SCROLL_UP, MouseEventType.SCROLL_DOWN):
                return under(event)
            sc = self.toasts.screen
            if kind == MouseEventType.MOUSE_DOWN:
                self._down = toast
                if sc is not None:
                    sc._press = None
                return NotImplemented
            if kind == MouseEventType.MOUSE_UP:
                down, self._down = self._down, None
                if sc is not None:
                    sc._press = None
                if down is toast and event.button == MouseButton.LEFT:
                    self.toasts.drop(toast)
                    return None
            return NotImplemented

        return handle

    def _claim(self, screen, mouse_handlers, toast, x0, end, y) -> None:
        """Row `y` from `x0` to `end` is this toast's: no escape the transcript
        left there, and its handler and no other."""
        escapes = screen.zero_width_escapes[y]
        for x in range(x0, end):
            escapes.pop(x, None)
        under = mouse_handlers.mouse_handlers[y][x0]
        mouse_handlers.set_mouse_handler_for_range(
            x0, end, y, y + 1, self._mouse(toast, under)
        )

    def write_to_screen(
        self,
        screen,
        mouse_handlers,
        write_position,
        parent_style,
        erase_bg,
        z_index,
    ) -> None:
        tt = self.toasts
        tt._flush_waiting()
        sc = tt.screen
        t = getattr(sc, "theme", None)
        if t is None:
            return
        # Held while a card, a panel, the overlay or the palette is up:
        # the corner is the transcript's, and those stand over it.
        try:
            if not sc.corner_free():
                return
        except Exception:  # noqa: BLE001
            pass
        with tt._lock:
            items = list(tt.items)
        w = min(tt.toast_width(), write_position.width)
        x0 = write_position.xpos
        y = write_position.ypos
        bottom = min(write_position.ypos + write_position.height, tt._bottom())
        ghosts = _see_through()
        glass = f"bg:{t.status_bg}"
        tone = {
            "ok": t.ok,
            "bad": t.error,
            "peer": t.accent,
            "note": t.primary,
        }
        for toast in items:
            y += toast.lift
            rows = tt.rows(toast)
            for n, row in enumerate(rows):
                if y >= bottom:
                    return
                body = 0 < n < len(rows) - 1
                x = x0
                end = x0 + w
                self._claim(screen, mouse_handlers, toast, x0, end, y)
                line = screen.data_buffer[y]
                last = None
                for role, text in row:
                    if toast.faint and ghosts:
                        fg = t.ghost
                    elif role in tone:
                        fg = tone[role]
                    else:
                        fg = {
                            "rim": t.rim,
                            "shade": t.shade,
                            "text": t.text,
                            "muted": t.muted,
                        }.get(role, t.text)
                    bold = " bold" if role in tone and not toast.faint else ""
                    style = f"{parent_style} {glass} fg:{fg}{bold}"
                    for ch in text:
                        c = Char(ch, style)
                        cw = c.width
                        if cw <= 0:
                            if last is not None:
                                p = line[last]
                                line[last] = Char(p.char + ch, p.style)
                            continue
                        if x + cw > end:
                            break
                        line[x] = c
                        for k in range(1, cw):
                            line[x + k] = Char("", style)
                        last = x
                        x += cw
                # The rest of the row: glass, and on a body row
                # the transcript showing through it.
                while x < end:
                    under = line[x]
                    if body and ghosts and x > x0 + 1 and under.char.strip():
                        ch = under.char
                        cw = max(1, under.width)
                        if x + cw > end:
                            ch, cw = " ", 1
                        line[x] = Char(
                            ch, f"{parent_style} {glass} fg:{t.ghost}"
                        )
                        for k in range(1, cw):
                            line[x + k] = Char("", f"{parent_style} {glass}")
                        x += cw
                    else:
                        line[x] = Char(" ", f"{parent_style} {glass}")
                        x += 1
                y += 1


def _see_through() -> bool:
    """Whether the transcript may show through: a colour of its own is what
    tells it from the toast's words, so only where colour is drawn finely
    enough to carry that."""
    from yvsai.ui import colours

    return colours.detect() in (colours.Depth.TRUE, colours.Depth.C256)


# -- the doors the program's notices go through --------------------------------


def say(app, *args, **kw) -> None:
    """Put a toast up on `app`'s screen, if it has one."""
    try:
        sc = getattr(app, "screen", None)
        tt = getattr(sc, "toasts", None) if sc is not None else None
        if tt is not None:
            tt.push(*args, **kw)
    except Exception:  # noqa: BLE001
        pass
