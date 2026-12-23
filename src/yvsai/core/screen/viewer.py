"""The viewer: a view-only window onto a private screen."""

from __future__ import annotations

import ctypes
import ctypes.util
import json
import math
import os
import sys
import threading
import time
import types
from typing import NamedTuple

from yvsai.core.screen import x11

TITLE = "yvsai private screen (view only)"
# What the agent's pointer, a press and a call in flight are drawn in, and the
# pointer's edge
POINTER_RGB = (0x8A, 0x4F, 0xE0)
EDGE_RGB = (0x14, 0x0C, 0x24)
# A press is ringed for this long, at this radius and width in the window's
# pixels; the frame of a call in flight is as wide.
MARK_S = 0.9
RING_R, _RING_T = 14, 3
BUSY_S = 330.0
# What the title says of a call, cut to this, and the ways one ends.
SAY_CAP = 120
_ENDS = frozenset({"done", "refused", "failed", "stopped", "not approved"})
_RINGS = 8
# How often the screen is read. Each read is the whole screen, a few
# milliseconds; nothing is drawn when it has not changed.
FRAME_S = 0.15
# The most a screen is shrunk by, however small the display it is on.
MAX_SHRINK = 8

CLOSED = 10
SCREEN_GONE = 3
CANNOT = 4

_LINE = 4096

# X.h: ExposureMask | StructureNotifyMask.
_EVENTS = (1 << 15) | (1 << 17)
_EXPOSE, _DESTROY, _CONFIGURE, _CLIENT_MESSAGE = 12, 17, 22, 33
_ZPIXMAP, _MSB_FIRST, _REPLACE = 2, 1, 0
_XA_CARDINAL, _XA_ATOM = 6, 4
_INPUT_HINT = 1 << 0
_P_MIN_SIZE = 1 << 4
# render.h: PictOpSrc, CPRepeat and RepeatPad, and one in 16.16.
_PICT_OP_SRC, _CP_REPEAT, _REPEAT_PAD = 1, 1 << 0, 2
_ONE = 1 << 16

_p, _i, _ui = ctypes.c_void_p, ctypes.c_int, ctypes.c_uint
_ul, _l, _s = ctypes.c_ulong, ctypes.c_long, ctypes.c_char_p

# Every call made on the user's display: name -> (result, arguments).
_TARGET = {
    "XOpenDisplay": (_p, [_s]),
    "XCloseDisplay": (_i, [_p]),
    "XDefaultScreen": (_i, [_p]),
    "XRootWindow": (_ul, [_p, _i]),
    "XDisplayWidth": (_i, [_p, _i]),
    "XDisplayHeight": (_i, [_p, _i]),
    "XDefaultVisual": (_p, [_p, _i]),
    "XDefaultDepth": (_i, [_p, _i]),
    "XBlackPixel": (_ul, [_p, _i]),
    "XCreateSimpleWindow": (_ul, [_p, _ul, _i, _i, _ui, _ui, _ui, _ul, _ul]),
    "XStoreName": (_i, [_p, _ul, _s]),
    "XInternAtom": (_ul, [_p, _s, _i]),
    "XSetWMProtocols": (_i, [_p, _ul, _p, _i]),
    "XSetWMHints": (_i, [_p, _ul, _p]),
    "XSetWMNormalHints": (None, [_p, _ul, _p]),
    "XChangeProperty": (_i, [_p, _ul, _ul, _ul, _i, _i, _p, _i]),
    "XSelectInput": (_i, [_p, _ul, _l]),
    "XMapWindow": (_i, [_p, _ul]),
    "XCreateGC": (_p, [_p, _ul, _ul, _p]),
    "XCreateImage": (
        ctypes.POINTER(x11._XImage),
        [_p, _p, _ui, _i, _i, _p, _ui, _ui, _i, _i],
    ),
    "XPutImage": (_i, [_p, _ul, _p, _p, _i, _i, _i, _i, _ui, _ui]),
    "XCreatePixmap": (_ul, [_p, _ul, _ui, _ui, _ui]),
    "XFreePixmap": (_i, [_p, _ul]),
    "XClearWindow": (_i, [_p, _ul]),
    "XPending": (_i, [_p]),
    "XNextEvent": (_i, [_p, _p]),
    "XFlush": (_i, [_p]),
}
_RENDER = {
    "XRenderQueryExtension": (_i, [_p, _p, _p]),
    "XRenderFindVisualFormat": (_p, [_p, _p]),
    "XRenderCreatePicture": (_ul, [_p, _ul, _p, _ul, _p]),
    "XRenderFreePicture": (None, [_p, _ul]),
    "XRenderSetPictureTransform": (None, [_p, _ul, _p]),
    "XRenderSetPictureFilter": (None, [_p, _ul, _s, _p, _i]),
    "XRenderComposite": (
        None,
        [_p, _i, _ul, _ul, _ul, _i, _i, _i, _i, _i, _i, _ui, _ui],
    ),
}


class CannotDraw(RuntimeError):
    """The user's display cannot be drawn on; the sentence says why."""


class _WMHints(ctypes.Structure):
    _fields_ = [
        ("flags", _l),
        ("input", _i),
        ("initial_state", _i),
        ("icon_pixmap", _ul),
        ("icon_window", _ul),
        ("icon_x", _i),
        ("icon_y", _i),
        ("icon_mask", _ul),
        ("window_group", _ul),
    ]


class _SizeHints(ctypes.Structure):
    _fields_ = [
        ("flags", _l),
        ("x", _i),
        ("y", _i),
        ("width", _i),
        ("height", _i),
        ("min_width", _i),
        ("min_height", _i),
        ("max_width", _i),
        ("max_height", _i),
        ("width_inc", _i),
        ("height_inc", _i),
        ("min_aspect", _i * 2),
        ("max_aspect", _i * 2),
        ("base_width", _i),
        ("base_height", _i),
        ("win_gravity", _i),
    ]


class _Configure(ctypes.Structure):
    # Xlib.h's XConfigureEvent, through the size.
    _fields_ = [
        ("type", _i),
        ("serial", _ul),
        ("send_event", _i),
        ("display", _p),
        ("event", _ul),
        ("window", _ul),
        ("x", _i),
        ("y", _i),
        ("width", _i),
        ("height", _i),
    ]


class _PictAttrs(ctypes.Structure):
    # Xrender.h's XRenderPictureAttributes; only `repeat` is set.
    _fields_ = [
        ("repeat", _i),
        ("alpha_map", _ul),
        ("alpha_x_origin", _i),
        ("alpha_y_origin", _i),
        ("clip_x_origin", _i),
        ("clip_y_origin", _i),
        ("clip_mask", _ul),
        ("graphics_exposures", _i),
        ("subwindow_mode", _i),
        ("poly_edge", _i),
        ("poly_mode", _i),
        ("dither", _ul),
        ("component_alpha", _i),
    ]


class _ClientMessage(ctypes.Structure):
    # Xlib.h's XClientMessageEvent, through the first of its five longs.
    _fields_ = [
        ("type", _i),
        ("serial", _ul),
        ("send_event", _i),
        ("display", _p),
        ("window", _ul),
        ("message_type", _ul),
        ("format", _i),
        ("l", _l * 5),
    ]


# -- pixels -----------------------------------------------------------------


class Layout(NamedTuple):
    """How a display wants its pixels: bits in one, bytes in a row with its
    padding, whether the most significant byte comes first, and the red, green
    and blue masks."""

    bits: int
    line: int
    msb: bool
    masks: tuple[int, int, int]


_SAME = bytes(range(256))
_NONE = bytes(256)


def _run(mask: int) -> tuple[int, int]:
    """Where a channel sits in a pixel: its shift and its width."""
    if mask <= 0:
        raise CannotDraw(
            "its colours are indexed, not red, green and blue, and the "
            "viewer cannot paint those"
        )
    shift = (mask & -mask).bit_length() - 1
    width = (mask >> shift).bit_length()
    if mask >> shift != (1 << width) - 1:
        raise CannotDraw(f"its colour mask {mask:#x} is not one run of bits")
    return shift, width


def _tables(layout: Layout) -> list[list[bytes]]:
    """For each byte of a pixel, least significant first, and each of red,
    green and blue: what a channel value of 0 to 255 puts there."""
    if layout.bits not in (8, 16, 24, 32):
        raise CannotDraw(
            f"its pixels are {layout.bits} bits, which is not whole bytes"
        )
    runs = [_run(m) for m in layout.masks]
    out = []
    for k in range(layout.bits // 8):
        row = []
        for shift, width in runs:
            top = (1 << width) - 1
            row.append(
                bytes(
                    (((v * top + 127) // 255) << shift) >> (8 * k) & 0xFF
                    for v in range(256)
                )
            )
        out.append(row)
    return out


def paint(w: int, h: int, rgb: bytes, layout: Layout) -> bytes:
    """`rgb` as the image bytes `layout` asks for, rows padded."""
    tables = _tables(layout)
    size, n = layout.bits // 8, w * h
    planes = [rgb[c::3] for c in range(3)]
    pix = bytearray(n * size)
    for k, row in enumerate(tables):
        parts = [
            planes[c] if t == _SAME else planes[c].translate(t)
            for c, t in enumerate(row)
            if t != _NONE
        ]
        if not parts:
            continue
        if len(parts) == 1:
            byte = parts[0]
        else:
            acc = 0
            for part in parts:
                acc |= int.from_bytes(part, "little")
            byte = acc.to_bytes(n, "little")
        pix[(size - 1 - k if layout.msb else k) :: size] = byte
    row = w * size
    if layout.line == row:
        return bytes(pix)
    if layout.line < row:
        raise CannotDraw("its rows are shorter than the picture's")
    pad = bytes(layout.line - row)
    return b"".join(
        bytes(pix[r * row : (r + 1) * row]) + pad for r in range(h)
    )


def fit(w: int, h: int, sw: int, sh: int) -> int:
    """By how much a `w`×`h` screen is shrunk to sit inside nine tenths of an
    `sw`×`sh` display, with room for a title bar and a panel."""
    n = 1
    while n < MAX_SHRINK and (
        -(-w // n) > sw * 9 // 10 or -(-h // n) > sh * 9 // 10
    ):
        n += 1
    return n


_quarters: dict[int, list[bytes]] = {}


def _shares(k: int) -> list[bytes]:
    """`k` tables, one for each pixel of a block of `k`: the share of a value
    each adds to the block's average."""
    if k not in _quarters:
        _quarters[k] = [
            bytes((v + j) // k for v in range(256)) for j in range(k)
        ]
    return _quarters[k]


def shrink(w: int, h: int, rgb: bytes, n: int) -> tuple[int, int, bytes]:
    """The picture at one `n`th of its size, each pixel the average of an
    `n`×`n` block: the new width and height, and the picture."""
    if n <= 1:
        return w, h, rgb
    w2, h2 = -(-w // n), -(-h // n)
    shares = _shares(n * n)
    out = bytearray(w2 * h2 * 3)
    for c in range(3):
        plane, acc, j = rgb[c::3], 0, 0
        for dy in range(n):
            for dx in range(n):
                rows = []
                for r in range(0, h, n):
                    at = min(r + dy, h - 1) * w
                    row = plane[at + dx : at + w : n]
                    if len(row) < w2:
                        row += plane[at + w - 1 : at + w]
                    rows.append(row)
                acc += int.from_bytes(
                    b"".join(rows).translate(shares[j]), "little"
                )
                j += 1
        out[c::3] = acc.to_bytes(w2 * h2, "little")
    return w2, h2, bytes(out)


# The pointer: an arrow with its tip at the point, an edge and a fill.
_ARROW = (
    "X",
    "XX",
    "X.X",
    "X..X",
    "X...X",
    "X....X",
    "X.....X",
    "X......X",
    "X.......X",
    "X........X",
    "X.........X",
    "X......XXXXX",
    "X...X..X",
    "X..X X..X",
    "X.X  X..X",
    "XX    X..X",
    "X     X..X",
    "       XX",
)


def _runs(rows: tuple[str, ...]) -> list[tuple[int, int, int, bool]]:
    """Each row's stretches of one kind: (row, from, to, whether edge)."""
    out = []
    for y, row in enumerate(rows):
        x = 0
        while x < len(row):
            ch, x0 = row[x], x
            while x < len(row) and row[x] == ch:
                x += 1
            if ch != " ":
                out.append((y, x0, x, ch == "X"))
    return out


_ARROW_RUNS = _runs(_ARROW)


def mark_up(
    w: int,
    h: int,
    rgb: bytes,
    k: int = 1,
    pointer: tuple[int, int] | None = None,
    rings: tuple[tuple[int, int], ...] = (),
    busy: bool = False,
) -> bytes:
    """The screen's picture with what the agent is doing drawn into a copy of
    it: its pointer, a ring where it pressed, a frame while a call is in
    flight."""
    if pointer is None and not rings and not busy:
        return rgb
    buf = bytearray(rgb)
    k = max(1, k)
    fill, edge = bytes(POINTER_RGB), bytes(EDGE_RGB)

    def row(y: int, x0: int, x1: int, colour: bytes) -> None:
        if 0 <= y < h:
            x0, x1 = max(0, x0), min(w, x1)
            if x0 < x1:
                i = (y * w + x0) * 3
                buf[i : i + (x1 - x0) * 3] = colour * (x1 - x0)

    if busy:
        t = min(_RING_T * k, h // 2, w // 2)
        for y in range(h):
            if y < t or y >= h - t:
                row(y, 0, w, fill)
            else:
                row(y, 0, t, fill)
                row(y, w - t, w, fill)
    for cx, cy in rings:
        outer, inner = RING_R * k, (RING_R - _RING_T) * k
        for dy in range(-outer, outer + 1):
            y = cy + dy
            if not 0 <= y < h:
                continue
            o = math.isqrt(outer * outer - dy * dy)
            if abs(dy) > inner:
                row(y, cx - o, cx + o + 1, fill)
            else:
                i = math.isqrt(inner * inner - dy * dy)
                row(y, cx - o, cx - i, fill)
                row(y, cx + i + 1, cx + o + 1, fill)
    if pointer is not None:
        px, py = pointer
        for y, x0, x1, is_edge in _ARROW_RUNS:
            for j in range(k):
                row(
                    py + y * k + j,
                    px + x0 * k,
                    px + x1 * k,
                    edge if is_edge else fill,
                )
    return bytes(buf)


def _one_line(text: str) -> str:
    """What a title can carry: one line, nothing that is not printed, cut to
    `SAY_CAP`."""
    flat = "".join(ch if ch.isprintable() else " " for ch in text)
    return " ".join(flat.split())[:SAY_CAP]


class _Feed:
    """What the driver has said down the pipe, and what the window makes of it
    at a moment."""

    def __init__(self):
        self._lock = threading.Lock()
        self._say = self._how = ""
        self._open = False
        self._since = 0.0
        self._presses: list[tuple[int, int, float]] = []

    def take(self, line: bytes, now: float | None = None) -> None:
        try:
            what = json.loads(line)
        except ValueError:
            return
        if not isinstance(what, dict):
            return
        now = time.monotonic() if now is None else now
        say, how, at = what.get("say"), what.get("done"), what.get("at")
        with self._lock:
            if isinstance(say, str) and (flat := _one_line(say)):
                self._say, self._how = flat, ""
                self._open, self._since = True, now
            if isinstance(how, str) and how in _ENDS and self._open:
                self._open, self._how = False, how
            if (
                isinstance(at, list)
                and len(at) == 2
                and all(type(n) is int and abs(n) <= 32767 for n in at)
            ):
                self._presses.append((at[0], at[1], now))
                del self._presses[:-_RINGS]

    def state(
        self, now: float
    ) -> tuple[str, bool, tuple[tuple[int, int], ...]]:
        """The title, whether a call is in flight, and the presses still
        ringed."""
        with self._lock:
            if not self._say:
                title = TITLE
            elif self._open:
                title = f"{self._say}… — {TITLE}"
            else:
                title = f"{self._say} — {self._how} — {TITLE}"
            busy = self._open and now - self._since < BUSY_S
            rings = tuple(
                (x, y) for x, y, t in self._presses if 0 <= now - t < MARK_S
            )
            return title, busy, rings


class Plan(NamedTuple):
    """How a screen is put in a window: the whole number it is averaged by
    first, the size of the image that leaves, and the rectangle of the window
    it is drawn in."""

    n: int
    iw: int
    ih: int
    dx: int
    dy: int
    dw: int
    dh: int


def plan(sw: int, sh: int, ww: int, wh: int, smooth: bool) -> Plan:
    """Where an `sw`×`sh` screen goes in a `ww`×`wh` window."""
    ww, wh = max(1, ww), max(1, wh)
    if not smooth:
        n = 1
        while n < MAX_SHRINK and (-(-sw // n) > ww or -(-sh // n) > wh):
            n += 1
        iw, ih = -(-sw // n), -(-sh // n)
        return Plan(n, iw, ih, (ww - iw) // 2, (wh - ih) // 2, iw, ih)
    if ww * sh <= wh * sw:
        dw, dh = ww, max(1, round(sh * ww / sw))
    else:
        dw, dh = max(1, round(sw * wh / sh)), wh
    # The most it can be averaged by and still be no smaller than it is
    # drawn.
    n = 1
    while n < MAX_SHRINK and (
        -(-sw // (n + 1)) >= dw and -(-sh // (n + 1)) >= dh
    ):
        n += 1
    return Plan(
        n, -(-sw // n), -(-sh // n), (ww - dw) // 2, (wh - dh) // 2, dw, dh
    )


# -- the user's display ---------------------------------------------------


def _target(smooth: bool = True) -> types.SimpleNamespace:
    """The calls in `_TARGET`, declared, on an object that holds no others."""
    lib = ctypes.CDLL(x11._x11()._name)
    held = types.SimpleNamespace(smooth=False)
    for name, (result, args) in _TARGET.items():
        fn = getattr(lib, name)
        fn.restype, fn.argtypes = result, args
        setattr(held, name, fn)
    if not smooth:
        return held
    try:
        more = ctypes.CDLL(
            ctypes.util.find_library("Xrender") or "libXrender.so.1"
        )
        fns = {name: getattr(more, name) for name in _RENDER}
    except (OSError, AttributeError):
        return held
    for name, fn in fns.items():
        fn.restype, fn.argtypes = _RENDER[name]
        setattr(held, name, fn)
    held.smooth = True
    return held


class _Window:
    """One window on the user's display that takes no keyboard and any size:
    the screen's picture fills it, its shape kept."""

    def __init__(
        self,
        target: str,
        w: int,
        h: int,
        size: tuple[int, int] | None = None,
        smooth: bool = True,
    ):
        x = self.x = _target(smooth)
        d = self.d = x.XOpenDisplay(target.encode())
        if not d:
            raise CannotDraw(f"could not open the display {target}")
        scr = self.scr = x.XDefaultScreen(d)
        self.sw, self.sh = w, h
        dw, dh = x.XDisplayWidth(d, scr), x.XDisplayHeight(d, scr)
        self.visual = x.XDefaultVisual(d, scr)
        self.depth = x.XDefaultDepth(d, scr)
        self.fmt = None
        self.smooth = x.smooth and self._extension()
        low = (max(1, w // MAX_SHRINK), max(1, h // MAX_SHRINK))
        self.fitted = False
        if size is None:
            # Nobody has sized it: the screen's own size, or the
            # whole fraction of it that sits inside the display.
            self.n = fit(w, h, dw, dh)
            self.ww, self.wh = -(-w // self.n), -(-h // self.n)
            if self.n > 1 and self.smooth:
                # Scaled, it need not be a whole fraction: the
                # largest window of the screen's shape inside
                # nine tenths of the display.
                aw, ah = dw * 9 // 10, dh * 9 // 10
                if aw * h <= ah * w:
                    fw, fh = aw, aw * h // w
                else:
                    fw, fh = ah * w // h, ah
                self.ww, self.wh = max(fw, low[0]), max(fh, low[1])
                self.n, self.fitted = 1, True
        else:
            self.n = 0
            self.ww = min(max(size[0], low[0]), dw)
            self.wh = min(max(size[1], low[1]), dh)
        self._imgs: dict = {}
        self._held = None
        self._source = None
        self.pm = self.spic = self.wpic = self.win = 0
        # The image first: what it reports is whether this display can
        # be painted at all, and a window that cannot be drawn in is
        # not opened.
        self._lay()
        win = self.win = x.XCreateSimpleWindow(
            d,
            x.XRootWindow(d, scr),
            0,
            0,
            self.ww,
            self.wh,
            0,
            0,
            x.XBlackPixel(d, scr),
        )
        x.XStoreName(d, win, TITLE.encode())
        hints = _WMHints(flags=_INPUT_HINT, input=0)
        x.XSetWMHints(d, win, ctypes.byref(hints))
        zero = _ul(0)
        x.XChangeProperty(
            d,
            win,
            x.XInternAtom(d, b"_NET_WM_USER_TIME", 0),
            _XA_CARDINAL,
            32,
            _REPLACE,
            ctypes.byref(zero),
            1,
        )
        # A floor and no ceiling.
        floor = _SizeHints(
            flags=_P_MIN_SIZE, min_width=low[0], min_height=low[1]
        )
        x.XSetWMNormalHints(d, win, ctypes.byref(floor))
        self.delete = _ul(x.XInternAtom(d, b"WM_DELETE_WINDOW", 0))
        x.XSetWMProtocols(d, win, ctypes.byref(self.delete), 1)
        x.XSelectInput(d, win, _EVENTS)
        self.gc = x.XCreateGC(d, win, 0, None)
        if self.smooth:
            self.wpic = x.XRenderCreatePicture(d, win, self.fmt, 0, None)
        x.XMapWindow(d, win)
        x.XFlush(d)

    @property
    def k(self) -> int:
        """How many of the screen's pixels this window draws as one, to the
        nearest whole number: what a mark is drawn larger by."""
        return max(1, round(self.sw / self.p.dw))

    def name(self, title: str) -> None:
        """The title a window manager shows: `_NET_WM_NAME`, which is UTF-8."""
        x, d = self.x, self.d
        raw = title.encode("utf-8", "replace")
        x.XChangeProperty(
            d,
            self.win,
            x.XInternAtom(d, b"_NET_WM_NAME", 0),
            x.XInternAtom(d, b"UTF8_STRING", 0),
            8,
            _REPLACE,
            ctypes.create_string_buffer(raw, len(raw)),
            len(raw),
        )
        x.XFlush(d)

    def _extension(self) -> bool:
        """Whether this display's server scales pictures: the RENDER extension,
        and a format for the visual the window is drawn in."""
        x, d = self.x, self.d
        first, error = _i(), _i()
        if not x.XRenderQueryExtension(
            d, ctypes.byref(first), ctypes.byref(error)
        ):
            return False
        self.fmt = x.XRenderFindVisualFormat(d, self.visual)
        return bool(self.fmt)

    def _lay(self) -> None:
        """Lay the picture out for the window's size as it is now: the image it
        leaves as, and where it is to be scaled, the pixmap the server scales
        from and by how much."""
        x, d = self.x, self.d
        p = plan(self.sw, self.sh, self.ww, self.wh, self.smooth)
        key = (p.iw, p.ih)
        kept = self._imgs.get(key)
        if kept is None:
            img = x.XCreateImage(
                d, self.visual, self.depth, _ZPIXMAP, 0, None, *key, 32, 0
            )
            if not img:
                raise CannotDraw("its server made no image to draw with")
            im = img.contents
            layout = Layout(
                im.bits_per_pixel,
                im.bytes_per_line,
                im.byte_order == _MSB_FIRST,
                (im.red_mask, im.green_mask, im.blue_mask),
            )
            _tables(layout)
            # The layout with its image: a row is as long as the
            # image is wide, so one image's layout paints noise
            # into another.
            kept = self._imgs[key] = (img, layout)
        self.img, self.layout = kept
        if (p.dw, p.dh) != key:
            if self._source != key:
                if self.pm:
                    x.XRenderFreePicture(d, self.spic)
                    x.XFreePixmap(d, self.pm)
                self.pm = x.XCreatePixmap(
                    d, x.XRootWindow(d, self.scr), *key, self.depth
                )
                # Past the picture's edge is its edge again, or
                # the filter blends the last row and column
                # with nothing.
                edge = _PictAttrs(repeat=_REPEAT_PAD)
                self.spic = x.XRenderCreatePicture(
                    d, self.pm, self.fmt, _CP_REPEAT, ctypes.byref(edge)
                )
                x.XRenderSetPictureFilter(d, self.spic, b"bilinear", None, 0)
                self._source = key
            # From a place in the window to the place in the
            # picture.
            m = ((_i * 3) * 3)()
            m[0][0] = round(p.iw * _ONE / p.dw)
            m[1][1] = round(p.ih * _ONE / p.dh)
            m[2][2] = _ONE
            x.XRenderSetPictureTransform(d, self.spic, ctypes.byref(m))
        self.p = p
        # What the window showed at its last size is cleared before the
        # next frame: the picture may be smaller, or elsewhere.
        self._stale = True

    def events(self) -> str | None:
        """What happened to the window since the last ask: "closed", "resized"
        (it has another size, and is laid out for it), "exposed" (it needs
        drawing again), or nothing."""
        x, d, seen, size = self.x, self.d, None, None
        buf = (_l * 24)()
        while x.XPending(d):
            x.XNextEvent(d, ctypes.byref(buf))
            kind = ctypes.cast(buf, ctypes.POINTER(_i))[0]
            if kind == _DESTROY:
                return "closed"
            if kind == _CLIENT_MESSAGE:
                ev = ctypes.cast(buf, ctypes.POINTER(_ClientMessage))[0]
                if ev.l[0] == self.delete.value:
                    return "closed"
            elif kind == _CONFIGURE:
                ev = ctypes.cast(buf, ctypes.POINTER(_Configure))[0]
                if ev.window == self.win:
                    size = (ev.width, ev.height)
            elif kind == _EXPOSE:
                seen = "exposed"
        if size is not None and size != (self.ww, self.wh) and min(size) > 0:
            self.ww, self.wh = size
            self._lay()
            return "resized"
        return seen

    def show(self, w: int, h: int, rgb: bytes) -> None:
        p, x, d = self.p, self.x, self.d
        w2, h2, small = shrink(w, h, rgb, p.n)
        if (w2, h2) != (p.iw, p.ih):
            return
        data = paint(w2, h2, small, self.layout)
        # Kept until the next one: the image points into it.
        self._held = ctypes.create_string_buffer(data, len(data))
        self.img.contents.data = ctypes.cast(self._held, _p).value
        if self._stale:
            x.XClearWindow(d, self.win)
            self._stale = False
        if (p.dw, p.dh) == (w2, h2):
            # Its own size: put as it is, pixel for pixel.
            x.XPutImage(
                d, self.win, self.gc, self.img, 0, 0, p.dx, p.dy, w2, h2
            )
        else:
            x.XPutImage(d, self.pm, self.gc, self.img, 0, 0, 0, 0, w2, h2)
            x.XRenderComposite(
                d,
                _PICT_OP_SRC,
                self.spic,
                0,
                self.wpic,
                0,
                0,
                0,
                0,
                p.dx,
                p.dy,
                p.dw,
                p.dh,
            )
        x.XFlush(d)

    def close(self) -> None:
        """Give the connection back; the window goes with it."""
        d, self.d = self.d, None
        if d:
            self.x.XCloseDisplay(d)


# -- the process ------------------------------------------------------------


def _say(**what) -> None:
    sys.stdout.write(json.dumps(what) + "\n")
    sys.stdout.flush()


def _tell(what: dict, fd: int = 1) -> bool:
    """A line the driver may never read: written without waiting, and dropped
    where the pipe is full or gone."""
    try:
        os.write(fd, (json.dumps(what) + "\n").encode())
    except OSError:
        return False
    return True


def _sized(v) -> tuple[int, int] | None:
    """A size as the driver may hand one: two whole numbers above nought, or
    nothing."""
    if (
        isinstance(v, list)
        and len(v) == 2
        and all(type(n) is int and 0 < n <= 32767 for n in v)
    ):
        return v[0], v[1]
    return None


def _first() -> bytes:
    """The pipe's first line, a byte at a time off the descriptor."""
    line = b""
    while len(line) < _LINE and not line.endswith(b"\n"):
        byte = os.read(0, 1)
        if not byte:
            break
        line += byte
    return line


def _lifeline(feed: _Feed | None = None) -> None:
    """End with the pipe, and until then hand each line on it to `feed`."""
    buf = b""
    try:
        while True:
            piece = os.read(0, _LINE)
            if not piece:
                break
            if feed is None:
                continue
            *lines, buf = (buf + piece).split(b"\n")
            if len(buf) > _LINE:
                buf = b""  # a line that never ends is not one
            for line in lines:
                try:
                    feed.take(line)
                except Exception:  # noqa: BLE001
                    pass
    except OSError:
        pass
    os._exit(0)


def view_main(spec: str) -> int:
    try:
        conf = json.loads(spec)
        number, target = conf["number"], conf["target"]
        first = json.loads(_first())
        cookie, token = bytes.fromhex(first["cookie"]), first["token"]
        if (
            type(number) is not int
            or not isinstance(target, str)
            or not isinstance(token, str)
        ):
            raise ValueError
    except (ValueError, KeyError, TypeError, OSError):
        _say(error="the viewer was started with nothing to read")
        return CANNOT
    feed = _Feed()
    threading.Thread(target=_lifeline, args=(feed,), daemon=True).start()
    try:
        src = x11.Display.open(number, cookie, token)
        w, h = src.size()
    except x11.Gone:
        return SCREEN_GONE
    except (x11.Missing, x11.NotOurs, OSError, ValueError) as e:
        _say(error=str(e))
        return CANNOT
    try:
        win = _Window(target, w, h, _sized(conf.get("size")))
    except CannotDraw as e:
        _say(error=str(e))
        return CANNOT
    except (x11.Missing, OSError) as e:
        _say(error=str(e))
        return CANNOT
    _say(ok=True, size=[win.ww, win.wh], shrunk=win.n, fitted=win.fitted)
    os.set_blocking(1, False)
    told = (win.ww, win.wh)
    last = drawn = None
    named = TITLE
    while True:
        try:
            seen = win.events()
        except CannotDraw as e:
            _tell({"error": str(e)})
            return CANNOT
        now = (win.ww, win.wh)
        if now != told and seen != "resized":
            if _tell({"size": list(now)}):
                told = now
        if seen == "closed":
            return CLOSED
        at = None
        try:
            w, h, rgb = src.capture()
            at = src.pointer()
        except x11.Gone:
            return SCREEN_GONE
        except RuntimeError:
            rgb = None  # one capture that failed is one frame not drawn
        title, busy, rings = feed.state(time.monotonic())
        if title != named:
            win.name(title)
            named = title
        over = (at, rings, busy, win.k)
        if rgb is not None and (
            rgb != last or over != drawn or seen is not None
        ):
            win.show(w, h, mark_up(w, h, rgb, win.k, at, rings, busy))
            last, drawn = rgb, over
        time.sleep(FRAME_S)
