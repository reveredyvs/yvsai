"""The user's own shell, in a pane under the conversation."""

from __future__ import annotations

import errno
import fcntl
import functools
import os
import re
import signal
import struct
import subprocess
import termios

from prompt_toolkit.data_structures import Point
from prompt_toolkit.filters import Condition
from prompt_toolkit.key_binding import (
    ConditionalKeyBindings,
    KeyBindings,
    merge_key_bindings,
)
from prompt_toolkit.key_binding.key_processor import KeyPress
from prompt_toolkit.keys import Keys
from prompt_toolkit.layout import HSplit, VSplit, Window
from prompt_toolkit.layout.controls import (
    FormattedTextControl,
    UIContent,
    UIControl,
)
from prompt_toolkit.layout.dimension import Dimension as D
from prompt_toolkit.mouse_events import MouseEventType
from prompt_toolkit.utils import get_cwidth

try:
    import pyte
except ImportError:  # pragma: no cover
    pyte = None

NEEDS_PYTE = (
    "the shell pane draws with pyte, which is not installed here — "
    "pip install pyte. It is left out of the install on purpose, so only "
    "this pane needs it."
)

# How the key is printed: the mockup's spelling.
KEY = "^`"

# A third of the screen, the rule included, and never fewer than this many rows
# of shell while there is room for them.
ROWS_MIN = 6
SHARE = 3

# One read a callback. Small enough that a program printing without end leaves
# the loop free between reads for the key that leaves the shell.
CHUNK = 8192

# pyte stores a private mode shifted five bits left.
_DECCKM = 1 << 5  # cursor keys send SS3, not CSI
_PASTE = 2004 << 5
_ALT = frozenset({47, 1047, 1049})  # the alternate screen, three spellings

# What this process sets so its own children resolve its session and project. A
# new terminal has neither.
_NOT_A_TERMINALS = ("YVSAI_SESSION", "YVSAI_SCOPE", "COLUMNS", "LINES")

# Control and bidi characters a cell must never carry to the terminal: pyte
# draws only printable text, and this makes "only" a guarantee.
_SAFE = {
    c: " "
    for c in (
        *range(0x20),
        *range(0x7F, 0xA0),
        *range(0x202A, 0x202F),
        *range(0x2066, 0x206A),
    )
}

# `CSI < … `, `CSI = …` and `CSI > …`: pyte ignores the prefix and acts on the
# numbers, so modifyOtherKeys (`CSI > 4;2 m`) set underline.
_UNSUPPORTED = re.compile(rb"\x1b\[[<=>][0-9;:]*[\x20-\x2f]*[\x40-\x7e]")
_OPEN_TAIL = re.compile(rb"\x1b(\[[0-9;:<=>?]*[\x20-\x2f]*)?$")


# -- keys -------------------------------------------------------------------

_ARROWS = {
    Keys.Up: "A",
    Keys.Down: "B",
    Keys.Right: "C",
    Keys.Left: "D",
    Keys.Home: "H",
    Keys.End: "F",
}
_FIXED: dict = {
    Keys.Escape: "\x1b",
    Keys.ShiftEscape: "\x1b",
    Keys.ControlM: "\r",
    Keys.ControlJ: "\n",
    Keys.ControlI: "\t",
    Keys.BackTab: "\x1b[Z",
    Keys.PageUp: "\x1b[5~",
    Keys.PageDown: "\x1b[6~",
    Keys.Delete: "\x1b[3~",
    Keys.Insert: "\x1b[2~",
    Keys.ControlBackslash: "\x1c",
    Keys.ControlSquareClose: "\x1d",
    Keys.ControlCircumflex: "\x1e",
    Keys.ControlUnderscore: "\x1f",
    Keys.F1: "\x1bOP",
    Keys.F2: "\x1bOQ",
    Keys.F3: "\x1bOR",
    Keys.F4: "\x1bOS",
    Keys.F5: "\x1b[15~",
    Keys.F6: "\x1b[17~",
    Keys.F7: "\x1b[18~",
    Keys.F8: "\x1b[19~",
    Keys.F9: "\x1b[20~",
    Keys.F10: "\x1b[21~",
    Keys.F11: "\x1b[23~",
    Keys.F12: "\x1b[24~",
}
for _i, _ch in enumerate("abcdefghijklmnopqrstuvwxyz"):
    _FIXED.setdefault(Keys(f"c-{_ch}"), chr(_i + 1))
del _i, _ch


def keybytes(kp: KeyPress, app_cursor: bool = False) -> bytes:
    """What a terminal sends for this key press."""
    key, data = kp.key, kp.data
    # `Keys` is a str enum, so the order matters: a typed character is a
    # plain str, and a named key is a str as well.
    if not isinstance(key, Keys):
        return (data or key).encode("utf-8", "replace")
    if key == Keys.ControlH:
        # Backspace is DEL, what xterm sends and what a pty's erase is;
        # a real Ctrl-H keeps its own byte, which emacs reads as help.
        return b"\x08" if data == "\x08" else b"\x7f"
    if key in _ARROWS:
        lead = "\x1bO" if app_cursor else "\x1b["
        return (lead + _ARROWS[key]).encode()
    if key in _FIXED:
        return _FIXED[key].encode()
    if data and data != key.value and (data[0] == "\x1b" or len(data) == 1):
        return data.encode("utf-8", "replace")
    return b""


def paste_bytes(text: str, bracketed: bool) -> bytes:
    """A marker inside the pasted text is removed, or a paste could end its own
    bracket early and have the rest of itself typed as commands."""
    body = text.replace("\x1b[200~", "").replace("\x1b[201~", "")
    body = body.replace("\r\n", "\r").replace("\n", "\r")
    data = body.encode("utf-8", "replace")
    return b"\x1b[200~" + data + b"\x1b[201~" if bracketed else data


# -- the process ------------------------------------------------------------


def environment(base: dict | None = None) -> dict:
    """A new terminal's environment: the user's, less what this process set for
    its own children, with a TERM that describes pyte."""
    env = dict(os.environ if base is None else base)
    for name in _NOT_A_TERMINALS:
        env.pop(name, None)
    env["TERM"] = "xterm-256color"
    return env


def the_shell(env: dict) -> str:
    """`$SHELL`, else bash, else sh."""
    import shutil

    for cand in (env.get("SHELL", ""), "/bin/bash", "/bin/sh"):
        if not cand:
            continue
        path = cand if os.path.isabs(cand) else shutil.which(cand)
        if path and os.access(path, os.X_OK):
            return path
    return "/bin/sh"


def _take_tty() -> None:
    """In the child, before exec: the pty becomes its controlling terminal."""
    fcntl.ioctl(0, termios.TIOCSCTTY, 0)


def _winsize(fd: int, rows: int, cols: int) -> None:
    fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))


# -- colours ----------------------------------------------------------------

# pyte's names onto prompt_toolkit's. They are the shell's colours, not roles.
_NAMED = {
    "black": "ansiblack",
    "red": "ansired",
    "green": "ansigreen",
    "brown": "ansiyellow",
    "blue": "ansiblue",
    "magenta": "ansimagenta",
    "cyan": "ansicyan",
    "white": "ansigray",
    "brightblack": "ansibrightblack",
    "brightred": "ansibrightred",
    "brightgreen": "ansibrightgreen",
    "brightbrown": "ansibrightyellow",
    "brightblue": "ansibrightblue",
    "brightmagenta": "ansibrightmagenta",
    "bfightmagenta": "ansibrightmagenta",
    "brightcyan": "ansibrightcyan",
    "brightwhite": "ansiwhite",
}
_HEX = frozenset("0123456789abcdef")


def _colour(c: str) -> str:
    """One pyte colour as a prompt_toolkit one, or "" for the theme's."""
    if not c or c == "default":
        return ""
    if c in _NAMED:
        return _NAMED[c]
    h = c.lower()
    if len(h) != 6 or not _HEX.issuperset(h):
        return ""  # pyte formats an out-of-range 300 as three digits
    from yvsai.ui import roles

    if roles.is_sentinel(h):
        h = h[:2] + "03" + h[4:]
    return "#" + h


@functools.lru_cache(maxsize=1024)
def _style(fg, bg, bold, italics, underscore, strike, reverse, blink) -> str:
    parts = []
    if f := _colour(fg):
        parts.append(f"fg:{f}")
    if b := _colour(bg):
        parts.append(f"bg:{b}")
    for on, word in (
        (bold, "bold"),
        (italics, "italic"),
        (underscore, "underline"),
        (strike, "strike"),
        (reverse, "reverse"),
        (blink, "blink"),
    ):
        if on:
            parts.append(word)
    return " ".join(parts)


def _term_class():
    """Pyte's screen, made to survive what real programs send."""

    class _Term(pyte.Screen):
        def __init__(self, columns: int, lines: int, pane: Pane):
            super().__init__(columns, lines)
            self._pane = pane
            self._main = None  # the main screen, while the alternate is up

        def write_process_input(self, data: str) -> None:
            # A program asking where the cursor is, or what
            # terminal this is, is answered on the pty, as a
            # terminal answers it.
            self._pane.send(data.encode("utf-8", "replace"))

        def select_graphic_rendition(self, *attrs, private=False) -> None:
            if private:
                return
            super().select_graphic_rendition(*attrs)

        def set_mode(self, *modes, **kw) -> None:
            if kw.get("private") and _ALT.intersection(modes):
                rest = [m for m in modes if m not in _ALT]
                if rest:
                    super().set_mode(*rest, **kw)
                if self._main is None:
                    c = self.cursor
                    self._main = (
                        {y: dict(row) for y, row in self.buffer.items()},
                        (c.x, c.y, c.attrs),
                    )
                    self.erase_in_display(2)
                return
            super().set_mode(*modes, **kw)

        def reset_mode(self, *modes, **kw) -> None:
            if kw.get("private") and _ALT.intersection(modes):
                rest = [m for m in modes if m not in _ALT]
                if rest:
                    super().reset_mode(*rest, **kw)
                if self._main is not None:
                    rows, (x, y, attrs) = self._main
                    self._main = None
                    self.buffer.clear()
                    for at, cells in rows.items():
                        if at < self.lines:
                            self.buffer[at].update(cells)
                    self.cursor.x = min(x, self.columns - 1)
                    self.cursor.y = min(y, self.lines - 1)
                    self.cursor.attrs = attrs
                    self.dirty.update(range(self.lines))
                return
            super().reset_mode(*modes, **kw)

        def resize(self, lines=None, columns=None) -> None:
            # Shrink from under the cursor first. pyte's own resize
            # drops rows from the TOP
            lines = lines or self.lines
            spare = self.lines - 1 - self.cursor.y
            cut = min(max(0, self.lines - lines), max(0, spare))
            if cut:
                for y in range(self.lines - cut, self.lines):
                    self.buffer.pop(y, None)
                self.lines -= cut
            super().resize(lines, columns)
            self.set_margins()
            self.dirty.update(range(self.lines))

    return _Term


# -- the pane ---------------------------------------------------------------


class _Control(UIControl):
    """The shell's rows, drawn off pyte's grid, and the binding every key
    reaches while it is focused."""

    def __init__(self, pane: Pane):
        self.pane = pane

    def is_focusable(self) -> bool:
        return True

    def create_content(self, width: int, height: int) -> UIContent:
        p = self.pane
        t = p.term
        if t is None or width < 1 or height < 1:
            return UIContent(line_count=0)
        p.fit(height, width)
        rows = p.rows()
        y = max(0, min(t.cursor.y, t.lines - 1))
        # prompt_toolkit places the cursor by CHARACTER, pyte by cell:
        # after two wide characters pyte says cell 4 and the row's text
        # has two characters there.
        cur = Point(x=p.char_at(y, t.cursor.x), y=y)
        return UIContent(
            get_line=lambda i: rows[i] if 0 <= i < len(rows) else [],
            line_count=len(rows),
            cursor_position=cur,
            show_cursor=p.holds_keys() and not t.cursor.hidden,
        )

    def get_key_bindings(self):
        return self.pane._keys

    def mouse_handler(self, ev):
        # A click gives the shell the keyboard.
        if ev.event_type == MouseEventType.MOUSE_UP:
            self.pane.focus()
            return None
        return NotImplemented


class Pane:
    """One shell, its pty and its emulator, and the containers that draw it."""

    def __init__(self, screen):
        self.screen = screen
        self.proc: subprocess.Popen | None = None
        self.fd: int | None = None
        self.term = None
        self.stream = None
        self.cwd = ""
        self._pidfd: int | None = None
        self._loop = None
        # Per row: its fragments, and where each cell starts in their
        # text (`_line`).
        self._rows: dict[int, tuple[list, list]] = {}
        self._carry = b""
        self._pending = b""
        self._no_proc = False
        self._keys = self._own_keys()
        self._control = _Control(self)
        self.window = Window(
            content=self._control,
            wrap_lines=False,
            # The shell's programs say their own weight
            style="class:ground nobold",
        )
        self.container = HSplit(
            [
                Window(
                    height=D.exact(1),
                    content=FormattedTextControl(
                        lambda: self.rule(max(8, self.screen.width()))
                    ),
                    dont_extend_height=True,
                ),
                VSplit(
                    [
                        Window(width=D.exact(1)),
                        self.window,
                        Window(width=D.exact(1)),
                    ]
                ),
            ],
            height=lambda: D(
                min=1, preferred=self.want(), max=self.want(), weight=1000
            ),
        )

    # -- state ---------------------------------------------------------------

    @staticmethod
    def available() -> bool:
        return pyte is not None

    def is_open(self) -> bool:
        return self.proc is not None

    def holds_keys(self) -> bool:
        """The one answer to "does the shell have the keyboard": a live pane
        and the layout's real focus on it."""
        if self.proc is None or self.fd is None:
            return False
        try:
            return self.screen.app.layout.current_window is self.window
        except Exception:  # noqa: BLE001
            return False

    def want(self) -> int:
        """Rows for the pane, the rule included: a third of the screen, and
        never fewer than ROWS_MIN of shell while there is room."""
        try:
            h = int(self.screen.height())
        except Exception:  # noqa: BLE001
            h = 24
        return max(ROWS_MIN + 1, h // SHARE)

    def _size_now(self) -> tuple[int, int]:
        try:
            cols = int(self.screen.width())
        except Exception:  # noqa: BLE001
            cols = 80
        return max(1, self.want() - 1), max(1, cols - 2)

    def _mode(self, m: int) -> bool:
        return self.term is not None and m in self.term.mode

    def lines(self) -> list[str]:
        """What the shell shows, as text: for the tests, and nothing else."""
        return list(self.term.display) if self.term is not None else []

    # -- open, close, end ----------------------------------------------------

    def open(self, cwd: str, argv=None, env=None, loop=None) -> str:
        """Start the shell."""
        if pyte is None:
            return NEEDS_PYTE
        if self.proc is not None:
            return ""
        loop = loop or getattr(self.screen.app, "loop", None)
        if loop is None or loop.is_closed():
            # The reader lives on the screen's loop; with none
            # running there is nothing to draw the shell or read
            # it.
            return "there is no running screen to draw a shell in"
        env = environment() if env is None else dict(env)
        argv = list(argv) if argv else [the_shell(env)]
        rows, cols = self._size_now()
        try:
            master, slave = os.openpty()
        except OSError as e:
            return (
                f"could not open a terminal for the shell: {e.strerror or e}"
            )
        try:
            _winsize(master, rows, cols)
            proc = subprocess.Popen(
                argv,
                stdin=slave,
                stdout=slave,
                stderr=slave,
                cwd=cwd or None,
                env=env,
                start_new_session=True,
                preexec_fn=_take_tty,
                close_fds=True,
            )
        except (OSError, subprocess.SubprocessError) as e:
            os.close(master)
            why = getattr(e, "strerror", None) or str(e)
            return f"could not start {argv[0]}: {why}"
        finally:
            # The child holds its own copy; the parent's would keep
            # the slave open after the shell exits, and EOF would
            # never come.
            os.close(slave)
        os.set_blocking(master, False)
        self._emulator(rows, cols)
        self.cwd = cwd
        self._loop = loop
        self._pending = b""
        self.fd, self.proc = master, proc
        self._pidfd = None
        if hasattr(os, "pidfd_open"):
            try:
                self._pidfd = os.pidfd_open(proc.pid)
            except OSError:
                self._pidfd = None
        self._on_loop(self._attach)
        return ""

    def close(self) -> None:
        """The user's second `/shell`: hang it up, as closing a terminal window
        does."""
        if self.proc is not None:
            self._on_loop(self._close_now)

    def end(self, wait: float = 0.5) -> None:
        """Quitting: hang up, wait a moment, then kill."""
        proc = self.proc
        if proc is None:
            self.term = self.stream = None
            return
        self._hangup()
        self._detach()
        self._settle(proc, wait)

    def _on_loop(self, fn) -> None:
        loop = self._loop
        if loop is None or loop.is_closed():
            fn()
            return
        loop.call_soon_threadsafe(fn)

    def _attach(self) -> None:
        if self.fd is None:
            return
        try:
            self._loop.add_reader(self.fd, self._readable)
            if self._pidfd is not None:
                self._loop.add_reader(self._pidfd, self._exited)
        except Exception:  # noqa: BLE001
            self._close_now()
            return
        if self.container not in self.screen.slots["under"]:
            self.screen.slots["under"].append(self.container)
        self.focus()
        self.screen.invalidate()

    def _close_now(self) -> None:
        proc = self.proc
        if proc is None:
            return
        self._hangup()
        self._detach()
        self._reap(proc)

    def _hangup(self) -> None:
        """SIGHUP to the shell's group and to the terminal's foreground group,
        since a job runs in a group of its own."""
        groups = set()
        if self.fd is not None:
            try:
                groups.add(os.tcgetpgrp(self.fd))
            except OSError:
                pass
        if self.proc is not None:
            groups.add(self.proc.pid)  # a session leader leads its group
        for g in groups:
            if g and g > 1:
                try:
                    os.killpg(g, signal.SIGHUP)
                except OSError:
                    pass

    def _detach(self) -> None:
        """Let go of the fds and the layout."""
        loop = self._loop
        held = self.holds_keys()
        for fd in (self.fd, self._pidfd):
            if fd is None:
                continue
            if loop is not None:
                try:
                    loop.remove_reader(fd)
                    loop.remove_writer(fd)
                except Exception:  # noqa: BLE001
                    pass
            try:
                os.close(fd)
            except OSError:
                pass
        self.fd = self._pidfd = None
        self.proc = None
        self._pending = b""
        if held:
            try:
                self.screen.app.layout.focus(self._home())
            except Exception:  # noqa: BLE001
                pass
        try:
            self.screen.slots["under"].remove(self.container)
        except ValueError:
            pass
        self.term = self.stream = None
        self._rows = {}
        self._carry = b""
        try:
            self.screen.invalidate()
        except Exception:  # noqa: BLE001
            pass

    def _reap(self, proc) -> None:
        """Collect the shell without waiting on the loop: it has usually gone
        already; if not, it is killed a moment later."""
        if proc.poll() is not None:
            return
        loop = self._loop
        if loop is None or loop.is_closed():
            self._settle(proc, 0.5)
            return
        loop.call_later(1.0, self._settle, proc, 0.0)

    @staticmethod
    def _settle(proc, wait: float) -> None:
        try:
            proc.wait(timeout=wait)
            return
        except subprocess.TimeoutExpired:
            pass
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except OSError:
            pass
        try:
            proc.wait(timeout=0.5)
        except subprocess.TimeoutExpired:
            pass

    # -- the loop's callbacks ------------------------------------------------

    def _readable(self) -> None:
        try:
            fd = self.fd
            if fd is None:
                return
            try:
                data = os.read(fd, CHUNK)
            except BlockingIOError:
                return
            except OSError:
                data = b""  # EIO: the shell's side has closed
            if not data:
                self._close_now()
                return
            self.feed(data)
            if b"\n" in data:
                self._follow_cwd()
            self.screen.invalidate()
        except Exception:  # noqa: BLE001
            pass

    def _exited(self) -> None:
        # The shell itself is gone, though a job may still hold the
        # terminal: close the pane as a terminal window would.
        try:
            self._close_now()
        except Exception:  # noqa: BLE001
            pass

    def _follow_cwd(self) -> None:
        """The rule names where the shell is, read off the kernel when a line
        of output arrives."""
        if self._no_proc or self.proc is None:
            return
        try:
            self.cwd = os.readlink(f"/proc/{self.proc.pid}/cwd")
        except OSError as e:
            if e.errno == errno.ENOENT and not os.path.isdir("/proc/self"):
                self._no_proc = True

    # -- the emulator --------------------------------------------------------

    def _emulator(self, rows: int, cols: int) -> None:
        self.term = _term_class()(cols, rows, self)
        self.stream = pyte.ByteStream(self.term)
        self._rows = {}
        self._carry = b""

    def feed(self, data: bytes) -> None:
        """Bytes from the shell into the emulator, filtered first."""
        if self.term is None:
            return
        data = self._carry + data
        self._carry = b""
        m = _OPEN_TAIL.search(data)
        if m and len(data) - m.start() < 64:
            self._carry = data[m.start() :]
            data = data[: m.start()]
        data = _UNSUPPORTED.sub(b"", data)
        if not data:
            return
        try:
            self.stream.feed(data)
        except Exception:  # noqa: BLE001
            # A parser that raised is finished: every later feed
            # would raise StopIteration.
            self.stream = pyte.ByteStream(self.term)

    def fit(self, rows: int, cols: int) -> None:
        """The emulator and the pty at the pane's size, on the frame it
        changes."""
        t = self.term
        if t is None or (rows, cols) == (t.lines, t.columns):
            return
        t.resize(rows, cols)
        self._rows = {}
        if self.fd is not None:
            try:
                _winsize(self.fd, rows, cols)
            except OSError:
                pass

    def rows(self) -> list[list]:
        """Every row as fragments, rebuilding only what pyte marked."""
        t = self.term
        if t is None:
            return []
        for y in list(t.dirty) or ():
            self._rows.pop(y, None)
        t.dirty.clear()
        return [self.row(y) for y in range(t.lines)]

    def row(self, y: int) -> list:
        """One row as (style, text) fragments, exactly the screen's width in
        cells."""
        return self._line(y)[0] if self.term is not None else []

    def char_at(self, y: int, x: int) -> int:
        """The index into row `y`'s text where cell `x` starts."""
        if self.term is None:
            return 0
        offs = self._line(y)[1]
        return offs[max(0, min(x, len(offs) - 1))]

    def _line(self, y: int) -> tuple[list, list]:
        t = self.term
        got = self._rows.get(y)
        if got is not None and y not in t.dirty:
            return got
        line = t.buffer[y]
        out: list = []
        offs: list[int] = []
        chars = 0
        style, run, width = None, [], 0
        for x in range(t.columns):
            offs.append(chars)
            ch = line[x]
            d = ch.data
            if d == "":
                continue  # the second cell of a wide character
            d = d.translate(_SAFE)
            w = get_cwidth(d)
            if w <= 0:
                d, w = " ", 1
            if width + w > t.columns:
                offs.pop()
                break
            st = _style(
                ch.fg,
                ch.bg,
                ch.bold,
                ch.italics,
                ch.underscore,
                ch.strikethrough,
                ch.reverse,
                ch.blink,
            )
            if st != style and run:
                out.append((style, "".join(run)))
                run = []
            style = st
            run.append(d)
            chars += len(d)
            width += w
        if run:
            out.append((style, "".join(run)))
        pad = t.columns - width
        if pad > 0:
            out.append(("", " " * pad))
        # Cells past a crop sit on the padding, one character each.
        offs += [
            min(chars + i, chars + max(pad, 1) - 1)
            for i in range(t.columns - len(offs))
        ]
        self._rows[y] = (out, offs)
        return out, offs

    # -- keys ----------------------------------------------------------------

    def _own_keys(self) -> KeyBindings:
        kb = KeyBindings()

        # Not eager: `c-@`, the mouse and the terminal's cursor reports
        # are specific bindings and must still outrank this.
        @kb.add(Keys.Any)
        def _(event):
            for kp in event.key_sequence:
                self.key(kp)

        return kb

    def key(self, kp: KeyPress) -> None:
        if kp.key == Keys.BracketedPaste:
            self.send(paste_bytes(kp.data, bracketed=self._mode(_PASTE)))
            return
        self.send(keybytes(kp, app_cursor=self._mode(_DECCKM)))

    def send(self, data: bytes) -> None:
        """Bytes to the shell."""
        if self.fd is None or not data:
            return
        if self._pending:
            self._pending += data
            return
        try:
            n = os.write(self.fd, data)
        except BlockingIOError:
            n = 0
        except OSError:
            return
        if n < len(data):
            self._pending = data[n:]
            if self._loop is not None:
                try:
                    self._loop.add_writer(self.fd, self._drain)
                except Exception:  # noqa: BLE001
                    self._pending = b""

    def _drain(self) -> None:
        try:
            if self.fd is None:
                return
            try:
                n = os.write(self.fd, self._pending)
            except BlockingIOError:
                return
            except OSError:
                n = len(self._pending)
            self._pending = self._pending[n:]
            if not self._pending:
                self._loop.remove_writer(self.fd)
        except Exception:  # noqa: BLE001
            pass

    # -- focus -----------------------------------------------------------------

    def _home(self):
        """Where the conversation's keyboard goes: a card's own field when one
        is waiting for an answer, then the find bar if it is open."""
        sc = self.screen
        if getattr(sc, "_secret", None) is not None:
            return sc._secret_control
        if getattr(sc, "_ask", None) is not None:
            return sc._ask_control
        home = getattr(sc, "_typing_home", None)
        if callable(home):
            return home()
        find = getattr(sc, "find", None)
        if find is not None and find.is_open:
            return find.window
        return sc.input

    def _card_waiting(self) -> bool:
        sc = self.screen
        return any(
            getattr(sc, name, None) is not None
            for name in ("_secret", "_ask", "_appr")
        )

    def focus(self) -> None:
        if self.fd is None:
            return
        try:
            self.screen.app.layout.focus(self.window)
        except Exception:  # noqa: BLE001
            return
        self.screen.invalidate()

    def leave(self) -> None:
        try:
            self.screen.app.layout.focus(self._home())
        except Exception:  # noqa: BLE001
            return
        self.screen.invalidate()

    def toggle(self) -> None:
        if self.holds_keys():
            self.leave()
        else:
            self.focus()

    # -- the rule --------------------------------------------------------------

    def where(self) -> str:
        """The folder for the rule, through the board's `clean`."""
        from yvsai.core.agentboard import clean

        home = os.path.expanduser("~")
        d = self.cwd or ""
        if home and home != "/" and (d == home or d.startswith(home + os.sep)):
            d = "~" + d[len(home) :]
        return clean(d)

    def rule(self, cols: int) -> list:
        from yvsai.ui import caps
        from yvsai.ui.render import visible_len

        a, b = caps.CAPS[0], caps.CAPS[1]
        if self.holds_keys():
            if self._card_waiting():
                full, short = (
                    f"a card is waiting · {KEY} to answer it",
                    f"{KEY} to answer",
                )
            else:
                full, short = (
                    f"focused · {KEY} back to the conversation",
                    f"{KEY} back",
                )
            lit = "class:status.val"
        else:
            full = short = f"{KEY} to the shell"
            lit = "class:rule"
        where = self.where()
        tries = [
            (f"shell · {where}" if where else "shell", full),
            ("shell", full),
            ("shell", short),
            ("shell", ""),
        ]
        for label, extra in tries:
            head = f"{a}━ {label} "
            tail = f" {extra} ━{b}" if extra else f"━{b}"
            room = cols - visible_len(head) - visible_len(tail)
            if room >= 1:
                frags = [("class:rule", head + "━" * room)]
                if extra:
                    frags += [("class:rule", " "), (lit, extra)]
                    frags.append(("class:rule", f" ━{b}"))
                else:
                    frags.append(("class:rule", f"━{b}"))
                return self.screen._sheen_frags(frags)
        return [("class:rule", caps.rule(a, "", "━", b, cols))]


def bindings(pane: Pane, table) -> object:
    """The application's keys: the conversation's whole table, switched off
    while the shell holds the keyboard, and `c-@` above it always."""
    own = KeyBindings()

    @own.add("c-@", filter=Condition(pane.is_open))
    def _(event):
        pane.toggle()

    return merge_key_bindings(
        [ConditionalKeyBindings(table, ~Condition(pane.holds_keys)), own]
    )
