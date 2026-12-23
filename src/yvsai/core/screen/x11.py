"""The X client of a private screen: open it, prove it is ours, see it."""

from __future__ import annotations

import contextlib
import ctypes
import functools
import hmac
import os
import socket
import struct
import threading
import zlib
from collections import OrderedDict
from dataclasses import dataclass

TOKEN_ATOM = "_YVSAI_SCREEN"

_COOKIE_NAME = b"MIT-MAGIC-COOKIE-1"
_COOKIE_BYTES = 16

# Xlib's constants, from X.h and Xlib.h.
_ZPIXMAP = 2
_IS_VIEWABLE = 2
_PROP_MODE_REPLACE = 0
_SUCCESS = 0
_MSB_FIRST = 1
_ALL_PLANES = ctypes.c_ulong(-1).value

_LOCK = threading.Lock()

# The connections whose server has gone, by the Display pointer Xlib hands the
# I/O error handler
_DEAD_LOCK = threading.Lock()
_dead: set[int] = set()

_libs: dict[str, ctypes.CDLL] = {}

_DECLARE_LOCK = threading.Lock()


class Missing(RuntimeError):
    """A system library this module needs is not installed; str names it."""


class NotOurs(RuntimeError):
    """The display answered and does not carry our token."""


class Gone(RuntimeError):
    """The private screen's server went away under an open connection."""


_GONE = "the private screen's server is gone"


class BadKey(ValueError):
    pass


class Interrupted(RuntimeError):
    """A key act stopped by `Display.interrupt()` at a stroke boundary."""

    def __init__(self, typed: int):
        super().__init__(f"stopped after {typed} keystrokes")
        self.typed = typed


# Focus values, from X.h: what XGetInputFocus answers for no focus and for the
# pointer root, and the arguments `focus` passes.
_NONE, _POINTER_ROOT = 0, 1
_LOCK_MASK = 1 << 1
_REVERT_TO_PARENT, _CURRENT_TIME = 2, 0


def _xid(xid) -> None:
    """Refuse what cannot be a window id before it reaches the server."""
    if type(xid) is not int or xid <= 0:
        raise ValueError(f"a window id is a positive number, not {xid!r}")


# Keysyms, from keysymdef.h.
_RETURN, _TAB, _SHIFT_L = 0xFF0D, 0xFF09, 0xFFE1
_MODIFIERS = {
    "ctrl": "Control_L",
    "alt": "Alt_L",
    "shift": "Shift_L",
    "super": "Super_L",
}

# The pause before a borrowed keycode is given to a different character.
_REBIND_SETTLE = 0.2

# The most one act may do. Every act holds the Display's lock until it is over,
# and a long one is the screen's stop waiting behind it.
MAX_CLICKS = 3
MAX_SCROLL = 50
MAX_TEXT = 500

# A drag is a path and not a jump.
DRAG_STEP = 24
DRAG_MIN = 8
DRAG_MAX = 40
DRAG_PAUSE = 0.012
DRAG_SETTLE = 0.12

# How long `close()` waits for calls already inside Xlib before it gives the
# connection up rather than free it under them (see `close`).
CLOSE_WALL = 5.0


def _counted(method):
    """Run a Display method counted in and out of `_inflight`, so that
    `close()` never frees the handle while it is in Xlib."""

    @functools.wraps(method)
    def counted(self, *args, **kwargs):
        with self._use():
            return method(self, *args, **kwargs)

    return counted


def _char_keysym(ch: str) -> int:
    """The keysym that types `ch`: its own number up to the end of Latin-1,
    where keysyms and code points agree, and the Unicode range above it."""
    if ch in "\n\r":
        return _RETURN
    if ch == "\t":
        return _TAB
    cp = ord(ch)
    if cp < 0x20 or 0x7F <= cp < 0xA0:
        raise ValueError(f"{ch!r} is a control character no key types")
    return cp if cp < 0x100 else 0x01000000 | cp


class _XImage(ctypes.Structure):
    # The head of Xlib's XImage, through the colour masks. The rest is
    # private to Xlib and only XDestroyImage reads it.
    _fields_ = [
        ("width", ctypes.c_int),
        ("height", ctypes.c_int),
        ("xoffset", ctypes.c_int),
        ("format", ctypes.c_int),
        ("data", ctypes.c_void_p),
        ("byte_order", ctypes.c_int),
        ("bitmap_unit", ctypes.c_int),
        ("bitmap_bit_order", ctypes.c_int),
        ("bitmap_pad", ctypes.c_int),
        ("depth", ctypes.c_int),
        ("bytes_per_line", ctypes.c_int),
        ("bits_per_pixel", ctypes.c_int),
        ("red_mask", ctypes.c_ulong),
        ("green_mask", ctypes.c_ulong),
        ("blue_mask", ctypes.c_ulong),
    ]


class _XModifierKeymap(ctypes.Structure):
    # Xlib.h's XModifierKeymap: eight rows of `max_keypermod` keycodes,
    # Shift, Lock, Control and Mod1 to Mod5, a zero where a row is short.
    _fields_ = [
        ("max_keypermod", ctypes.c_int),
        ("modifiermap", ctypes.POINTER(ctypes.c_ubyte)),
    ]


class _XWindowAttributes(ctypes.Structure):
    # Xlib.h's XWindowAttributes, whole, because Xlib writes all of it.
    _fields_ = [
        ("x", ctypes.c_int),
        ("y", ctypes.c_int),
        ("width", ctypes.c_int),
        ("height", ctypes.c_int),
        ("border_width", ctypes.c_int),
        ("depth", ctypes.c_int),
        ("visual", ctypes.c_void_p),
        ("root", ctypes.c_ulong),
        ("class_", ctypes.c_int),
        ("bit_gravity", ctypes.c_int),
        ("win_gravity", ctypes.c_int),
        ("backing_store", ctypes.c_int),
        ("backing_planes", ctypes.c_ulong),
        ("backing_pixel", ctypes.c_ulong),
        ("save_under", ctypes.c_int),
        ("colormap", ctypes.c_ulong),
        ("map_installed", ctypes.c_int),
        ("map_state", ctypes.c_int),
        ("all_event_masks", ctypes.c_long),
        ("your_event_mask", ctypes.c_long),
        ("do_not_propagate_mask", ctypes.c_long),
        ("override_redirect", ctypes.c_int),
        ("screen", ctypes.c_void_p),
    ]


class _XColor(ctypes.Structure):
    # Xlib.h's XColor: sixteen bits a channel, and the pixel the server
    # answers with.
    _fields_ = [
        ("pixel", ctypes.c_ulong),
        ("red", ctypes.c_ushort),
        ("green", ctypes.c_ushort),
        ("blue", ctypes.c_ushort),
        ("flags", ctypes.c_char),
        ("pad", ctypes.c_char),
    ]


_ERROR_HANDLER = ctypes.CFUNCTYPE(
    ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p
)
_IO_ERROR_HANDLER = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_void_p)
_IO_EXIT_HANDLER = ctypes.CFUNCTYPE(None, ctypes.c_void_p, ctypes.c_void_p)


@_ERROR_HANDLER
def _on_error(_dpy, _event):
    return 0


def _mark_dead(dpy) -> None:
    if dpy:
        with _DEAD_LOCK:
            _dead.add(dpy)


def _is_dead(dpy) -> bool:
    with _DEAD_LOCK:
        return dpy in _dead


@_IO_ERROR_HANDLER
def _on_io_error(dpy):
    _mark_dead(dpy)
    return 0


@_IO_EXIT_HANDLER
def _on_io_exit(dpy, _data):
    # Returning, rather than exiting, is what libX11 1.7 made possible: the
    # call that noticed the loss then fails and returns to us.
    _mark_dead(dpy)


def _call(fn, handle, *args, on_gone=None):
    """The one door to every Xlib call that carries a connection."""
    if _is_dead(handle):
        raise Gone(_GONE)
    result = fn(handle, *args)
    if _is_dead(handle):
        if result and on_gone is not None:
            on_gone(result)
        raise Gone(_GONE)
    return result


def _lib(name: str) -> ctypes.CDLL:
    lib = _libs.get(name)
    if lib is None:
        try:
            lib = ctypes.CDLL(name)
        except OSError:
            raise Missing(f"{name} is not installed") from None
        _libs[name] = lib
    return lib


def _x11() -> ctypes.CDLL:
    with _DECLARE_LOCK:
        return _x11_declared()


def _x11_declared() -> ctypes.CDLL:
    fresh = "libX11.so.6" not in _libs
    x = _lib("libX11.so.6")
    if not hasattr(x, "XSetIOErrorExitHandler"):
        raise Missing(
            "the private screen needs libX11 1.7 or later: on an older one,"
            " the screen's server going away would end this program"
        )
    if not fresh:
        return x
    p, ul, i, ui = ctypes.c_void_p, ctypes.c_ulong, ctypes.c_int, ctypes.c_uint
    pul, pi = ctypes.POINTER(ctypes.c_ulong), ctypes.POINTER(ctypes.c_int)
    sigs = {
        "XInitThreads": (i, []),
        "XSetErrorHandler": (p, [_ERROR_HANDLER]),
        "XSetIOErrorHandler": (p, [_IO_ERROR_HANDLER]),
        "XSetIOErrorExitHandler": (None, [p, _IO_EXIT_HANDLER, p]),
        "XSetAuthorization": (None, [ctypes.c_char_p, i, ctypes.c_char_p, i]),
        "XOpenDisplay": (p, [ctypes.c_char_p]),
        "XCloseDisplay": (i, [p]),
        "XConnectionNumber": (i, [p]),
        "XDefaultScreen": (i, [p]),
        "XDefaultRootWindow": (ul, [p]),
        "XDisplayWidth": (i, [p, i]),
        "XDisplayHeight": (i, [p, i]),
        "XInternAtom": (ul, [p, ctypes.c_char_p, i]),
        "XChangeProperty": (i, [p, ul, ul, ul, i, i, ctypes.c_char_p, i]),
        "XGetWindowProperty": (
            i,
            [p, ul, ul, ctypes.c_long, ctypes.c_long, i, ul]
            + [pul, pi, pul, pul, ctypes.POINTER(p)],
        ),
        "XSync": (i, [p, i]),
        "XFree": (i, [p]),
        "XGetImage": (ctypes.POINTER(_XImage), [p, ul, i, i, ui, ui, ul, i]),
        "XDestroyImage": (i, [ctypes.POINTER(_XImage)]),
        "XQueryTree": (
            i,
            [p, ul, pul, pul, ctypes.POINTER(pul), ctypes.POINTER(ui)],
        ),
        "XGetWindowAttributes": (
            i,
            [p, ul, ctypes.POINTER(_XWindowAttributes)],
        ),
        "XFetchName": (i, [p, ul, ctypes.POINTER(p)]),
        "XRaiseWindow": (i, [p, ul]),
        "XQueryPointer": (
            i,
            [p, ul, pul, pul, pi, pi, pi, pi, ctypes.POINTER(ui)],
        ),
        "XStringToKeysym": (ul, [ctypes.c_char_p]),
        "XDisplayKeycodes": (i, [p, pi, pi]),
        "XGetKeyboardMapping": (pul, [p, ctypes.c_ubyte, i, pi]),
        "XChangeKeyboardMapping": (i, [p, i, i, pul, i]),
        "XSetInputFocus": (i, [p, ul, i, ul]),
        "XGetModifierMapping": (ctypes.POINTER(_XModifierKeymap), [p]),
        "XFreeModifiermap": (i, [ctypes.POINTER(_XModifierKeymap)]),
        "XGetInputFocus": (i, [p, pul, pi]),
        "XDefaultColormap": (ul, [p, i]),
        "XAllocColor": (i, [p, ul, ctypes.POINTER(_XColor)]),
        "XSetWindowBackground": (i, [p, ul, ul]),
        "XClearWindow": (i, [p, ul]),
        "XMoveResizeWindow": (i, [p, ul, i, i, ui, ui]),
        "XGetAtomName": (p, [p, ul]),
    }
    for name, (res, args) in sigs.items():
        fn = getattr(x, name)
        fn.restype, fn.argtypes = res, args
    # A Display here is reached from tool threads. XInitThreads is only
    # effective when it is the first Xlib call in the process.
    x.XInitThreads()
    x.XSetErrorHandler(_on_error)
    x.XSetIOErrorHandler(_on_io_error)
    return x


def _xtst() -> ctypes.CDLL:
    with _DECLARE_LOCK:
        return _xtst_declared()


def _xtst_declared() -> ctypes.CDLL:
    fresh = "libXtst.so.6" not in _libs
    t = _lib("libXtst.so.6")
    if fresh:
        p, i, ui, ul = (
            ctypes.c_void_p,
            ctypes.c_int,
            ctypes.c_uint,
            ctypes.c_ulong,
        )
        sigs = {
            "XTestFakeMotionEvent": (i, [p, i, i, i, ul]),
            "XTestFakeButtonEvent": (i, [p, ui, i, ul]),
            "XTestFakeKeyEvent": (i, [p, ui, i, ul]),
            "XTestGrabControl": (i, [p, i]),
        }
        for name, (res, args) in sigs.items():
            fn = getattr(t, name)
            fn.restype, fn.argtypes = res, args
    return t


def xauth_record(cookie: bytes) -> bytes:
    """One Xauthority record carrying `cookie`, for any display number."""

    def field(b: bytes) -> bytes:
        return struct.pack(">H", len(b)) + b

    return (
        struct.pack(">H", 0xFFFF)
        + field(b"")
        + field(b"")
        + field(_COOKIE_NAME)
        + field(cookie)
    )


def _connect(x: ctypes.CDLL, number: int, cookie: bytes) -> int:
    """A connection to display `:number` made with `cookie` and no other."""
    if type(number) is not int or number < 0:
        raise ValueError(f"a display number is a whole number, not {number!r}")
    if len(cookie) != _COOKIE_BYTES:
        raise ValueError(f"a cookie is {_COOKIE_BYTES} bytes")
    name = f":{number}".encode()
    with _LOCK:
        x.XSetAuthorization(
            _COOKIE_NAME, len(_COOKIE_NAME), cookie, len(cookie)
        )
        try:
            handle = x.XOpenDisplay(name)
        finally:
            x.XSetAuthorization(None, 0, None, 0)
    if not handle:
        raise ConnectionRefusedError(
            f"display :{number} did not let this cookie in"
        )
    _call(x.XSetIOErrorExitHandler, handle, _on_io_exit, None)
    return handle


def _close(x, handle) -> None:
    """XCloseDisplay, unless the server is known to be gone; and after it, the
    pointer leaves `_dead`, since Xlib has now freed it whatever the close
    found."""
    if _is_dead(handle):
        return
    x.XCloseDisplay(handle)
    with _DEAD_LOCK:
        _dead.discard(handle)


def _peer_pid(x, handle) -> int | None:
    """The pid of the process on the other end of the connection, or None."""
    fd = _call(x.XConnectionNumber, handle)
    dup = os.dup(fd)
    try:
        sock = socket.socket(fileno=dup)
    except OSError:
        os.close(dup)
        return None
    try:
        if sock.family != socket.AF_UNIX:
            return None
        size = struct.calcsize("3i")
        creds = sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, size)
        return struct.unpack("3i", creds)[0]
    except OSError:
        return None
    finally:
        sock.close()


def set_token(number: int, cookie: bytes, token: str, server_pid: int) -> None:
    """Mark display `:number` as ours by writing `token` on its root window."""
    if not token:
        raise ValueError("an empty token proves nothing")
    if type(server_pid) is not int or server_pid <= 0:
        raise ValueError("a server pid is a positive whole number")
    x = _x11()
    handle = _connect(x, number, cookie)
    try:
        peer = _peer_pid(x, handle)
        if peer != server_pid:
            raise NotOurs(
                f"display :{number} is served by pid {peer}, not by the "
                f"server this program started ({server_pid}); nothing was "
                "written"
            )
        atom = _call(x.XInternAtom, handle, TOKEN_ATOM.encode(), 0)
        utf8 = _call(x.XInternAtom, handle, b"UTF8_STRING", 0)
        root = _call(x.XDefaultRootWindow, handle)
        data = token.encode()
        _call(
            x.XChangeProperty,
            handle,
            root,
            atom,
            utf8,
            8,
            _PROP_MODE_REPLACE,
            data,
            len(data),
        )
        _call(x.XSync, handle, 0)
    finally:
        _close(x, handle)


def _property(
    x, handle, window: int, atom: int, kind: int, fmt: int = 8
) -> bytes | None:
    """A property of `kind` and format `fmt` on `window`, whole, or None."""
    if not atom or not kind:
        return None
    got_type, got_format = ctypes.c_ulong(), ctypes.c_int()
    count, after = ctypes.c_ulong(), ctypes.c_ulong()
    data = ctypes.c_void_p()
    try:
        rc = _call(
            x.XGetWindowProperty,
            handle,
            window,
            atom,
            0,
            1024,
            0,
            0,
            ctypes.byref(got_type),
            ctypes.byref(got_format),
            ctypes.byref(count),
            ctypes.byref(after),
            ctypes.byref(data),
        )
        if (
            rc != _SUCCESS
            or got_type.value != kind
            or got_format.value != fmt
            or after.value
            or not data.value
        ):
            return None
        size = ctypes.sizeof(ctypes.c_long) if fmt == 32 else fmt // 8
        return ctypes.string_at(data.value, count.value * size)
    finally:
        if data.value:
            x.XFree(data)


def _wm_pid(raw: bytes | None) -> int | None:
    size = ctypes.sizeof(ctypes.c_long)
    if raw is None or len(raw) != size:
        return None
    v = ctypes.c_long.from_buffer_copy(raw).value
    return v if 0 < v <= 0xFFFFFFFF else None


def _channel_byte(mask: int, byte_order: int) -> int | None:
    for k in range(4):
        if mask == 0xFF << (8 * k):
            return 3 - k if byte_order == _MSB_FIRST else k
    return None


@dataclass(frozen=True)
class Window:
    xid: int
    title: str
    x: int
    y: int
    w: int
    h: int
    pid: int | None = None
    # Override-redirect: a menu's, a combo box's or a tooltip's window,
    # which no window manager would place and which takes no keyboard of
    # its own.
    popup: bool = False


@dataclass(frozen=True)
class Shape:
    """What a window says of itself, to whoever would place it: the hints a
    window manager reads, and a private screen has none."""

    kinds: tuple[str, ...] = ()
    transient: bool = False
    least: tuple[int, int] | None = None
    most: tuple[int, int] | None = None


# XSizeHints' flags for the two limits, and where each pair sits among the
# property's longs (Xutil.h).
_P_MIN_SIZE, _P_MAX_SIZE = 1 << 4, 1 << 5
_TYPE_PREFIX = "_NET_WM_WINDOW_TYPE_"
# The largest size X will give a window, either way (a CARD16).
_MAX_EDGE = 32767

_PROVEN = object()


class Display:
    """A connection to a display that has shown it carries our token."""

    def __init__(self, handle, number, *, _proof=None):
        if _proof is not _PROVEN:
            raise TypeError(
                "a Display is made by Display.open, which checks it"
            )
        self._handle = handle
        self.number = number
        self._lock = threading.RLock()
        # Set by `close()` before it waits for the lock
        self._closing = threading.Event()
        # Set by `interrupt()`, the stop that is not a close: Esc.
        self._interrupt = threading.Event()
        # Every call that uses the handle, input or look, is counted in
        # and out under `_calls`
        self._calls = threading.Condition()
        self._inflight = 0
        self._closed = False
        # How deep this thread is in counted calls
        self._depth = threading.local()
        self._lent: OrderedDict[int, int] = OrderedDict()
        self._held: dict[int, tuple[int, ...]] = {}
        self._spare: list[int] | None = None

    @classmethod
    def open(cls, number: int, cookie: bytes, token: str) -> Display:
        """Connect with `cookie` and refuse unless the root carries `token`."""
        if not token:
            raise ValueError("an empty token proves nothing")
        x = _x11()
        handle = _connect(x, number, cookie)
        try:
            atom = _call(x.XInternAtom, handle, TOKEN_ATOM.encode(), 1)
            utf8 = _call(x.XInternAtom, handle, b"UTF8_STRING", 1)
            root = _call(x.XDefaultRootWindow, handle)
            found = _property(x, handle, root, atom, utf8)
            ours = found is not None and hmac.compare_digest(
                found, token.encode()
            )
        except BaseException:
            _close(x, handle)
            raise
        if not ours:
            _close(x, handle)
            raise NotOurs(
                f"display :{number} does not carry this screen's token"
            )
        return cls(handle, number, _proof=_PROVEN)

    @contextlib.contextmanager
    def _use(self):
        """Count a call in for as long as it runs; `Gone` once `close()` has
        begun, so a new call never starts on a handle being freed."""
        depth = getattr(self._depth, "n", 0)
        if depth == 0:
            with self._calls:
                if self._closed or not self._handle:
                    raise Gone(f"display :{self.number} is closed")
                self._inflight += 1
        self._depth.n = depth + 1
        try:
            yield
        finally:
            self._depth.n = depth
            if depth == 0:
                with self._calls:
                    self._inflight -= 1
                    self._calls.notify_all()

    def _h(self):
        """The handle, or why there is none to use."""
        if not self._handle:
            raise Gone(f"display :{self.number} is closed")
        if _is_dead(self._handle):
            raise Gone(_GONE)
        return self._handle

    @_counted
    def size(self) -> tuple[int, int]:
        """The screen's size, after a round trip that proves it is there."""
        x, h = _x11(), self._h()
        _call(x.XSync, h, 0)
        screen = _call(x.XDefaultScreen, h)
        return (
            _call(x.XDisplayWidth, h, screen),
            _call(x.XDisplayHeight, h, screen),
        )

    @_counted
    def capture(self) -> tuple[int, int, bytes]:
        """The whole screen: width, height, and RGB bytes row by row."""
        x, h = _x11(), self._h()
        w, hh = self.size()
        root = _call(x.XDefaultRootWindow, h)
        img = _call(
            x.XGetImage,
            h,
            root,
            0,
            0,
            w,
            hh,
            _ALL_PLANES,
            _ZPIXMAP,
            on_gone=x.XDestroyImage,
        )
        if not img:
            raise RuntimeError(f"display :{self.number} could not be captured")
        try:
            im = img.contents
            masks = (im.red_mask, im.green_mask, im.blue_mask)
            where = [_channel_byte(m, im.byte_order) for m in masks]
            if (
                im.bits_per_pixel != 32
                or im.depth not in (24, 32)
                or None in where
                or len(set(where)) != 3
            ):
                raise RuntimeError(
                    f"display :{self.number} draws {im.depth}-bit colour in "
                    f"{im.bits_per_pixel}-bit pixels with masks "
                    + "/".join(f"{m:#x}" for m in masks)
                    + "; a capture cannot read that"
                )
            stride = im.bytes_per_line
            raw = ctypes.string_at(im.data, stride * im.height)
            if stride != w * 4:
                raw = b"".join(
                    raw[r * stride : r * stride + w * 4] for r in range(hh)
                )
            rgb = bytearray(w * hh * 3)
            for i, byte in enumerate(where):
                rgb[i::3] = raw[byte::4]
            return w, hh, bytes(rgb)
        finally:
            x.XDestroyImage(img)

    @_counted
    def windows(self) -> list[Window]:
        """The mapped top-level windows, in stacking order, front last."""
        x, h = _x11(), self._h()
        root, parent = ctypes.c_ulong(), ctypes.c_ulong()
        kids = ctypes.POINTER(ctypes.c_ulong)()
        n = ctypes.c_uint()
        top = _call(x.XDefaultRootWindow, h)
        try:
            ok = _call(
                x.XQueryTree,
                h,
                top,
                ctypes.byref(root),
                ctypes.byref(parent),
                ctypes.byref(kids),
                ctypes.byref(n),
            )
            if not ok:
                return []
            xids = [kids[i] for i in range(n.value)]
        finally:
            if kids:
                x.XFree(kids)
        out = []
        for xid in xids:
            a = _XWindowAttributes()
            if not _call(x.XGetWindowAttributes, h, xid, ctypes.byref(a)):
                continue
            if a.map_state != _IS_VIEWABLE or a.width <= 1 or a.height <= 1:
                continue
            out.append(
                Window(
                    xid,
                    self._title(xid),
                    a.x,
                    a.y,
                    a.width,
                    a.height,
                    self._pid(xid),
                    bool(a.override_redirect),
                )
            )
        return out

    def _pid(self, xid: int) -> int | None:
        x, h = _x11(), self._h()
        atom = _call(x.XInternAtom, h, b"_NET_WM_PID", 1)
        cardinal = _call(x.XInternAtom, h, b"CARDINAL", 1)
        return _wm_pid(_property(x, h, xid, atom, cardinal, 32))

    def _title(self, xid: int) -> str:
        """`_NET_WM_NAME`, which is UTF-8, then `WM_NAME` for an older program;
        "" when a window has neither."""
        x, h = _x11(), self._h()
        name_atom = _call(x.XInternAtom, h, b"_NET_WM_NAME", 1)
        utf8 = _call(x.XInternAtom, h, b"UTF8_STRING", 1)
        name = _property(x, h, xid, name_atom, utf8)
        if name is not None:
            return name.decode("utf-8", "replace")
        raw = ctypes.c_void_p()
        try:
            ok = _call(x.XFetchName, h, xid, ctypes.byref(raw))
            if not ok or not raw.value:
                return ""
            return ctypes.string_at(raw.value).decode("latin-1")
        finally:
            if raw.value:
                x.XFree(raw)

    # -- input
    # -------------------------------------------------------------

    def _going(self) -> None:
        if self._closing.is_set():
            raise Gone(f"display :{self.number} was closed during this act")

    def interrupt(self) -> None:
        """Stop a key act at its next stroke, from any thread; lock-free."""
        self._interrupt.set()

    def resume(self) -> None:
        """Let key acts run again after `interrupt()`."""
        self._interrupt.clear()

    @property
    def in_xlib(self) -> int:
        """How many calls are inside a `Display` method on this display now."""
        return self._inflight

    def _sync(self) -> None:
        """XSync, discarding the event queue."""
        _call(_x11().XSync, self._h(), 1)

    def immune(self) -> bool:
        """Have the server serve this connection while another client holds it
        grabbed; whether it could be asked."""
        try:
            t = _xtst()
        except Missing:
            return False
        with self._lock:
            _call(t.XTestGrabControl, self._h(), 1)
            self._sync()
        return True

    def _fake(self, name: str, *args) -> None:
        """One XTEST event, with no delay."""
        if not _call(getattr(_xtst(), name), self._h(), *args, 0):
            raise RuntimeError(
                f"display :{self.number} does not take XTEST input"
            )

    def _point(self, x: int, y: int) -> None:
        if type(x) is not int or type(y) is not int:
            raise ValueError(f"a point is two whole numbers, not {x!r}, {y!r}")
        w, h = self.size()
        if not (0 <= x < w and 0 <= y < h):
            raise ValueError(f"({x}, {y}) is off the {w}x{h} screen")

    @_counted
    def move(self, x: int, y: int) -> None:
        """Put the pointer at (x, y)."""
        _xtst()
        self._point(x, y)
        with self._lock:
            self._going()
            self._fake("XTestFakeMotionEvent", -1, x, y)
            self._sync()

    @_counted
    def click(self, x: int, y: int, button: int = 1, count: int = 1) -> None:
        """Move to (x, y) and press and release `button` `count` times."""
        _xtst()
        self._point(x, y)
        if type(button) is not int or not 1 <= button <= 9:
            raise ValueError(f"a button is 1 to 9, not {button!r}")
        if type(count) is not int or not 1 <= count <= MAX_CLICKS:
            raise ValueError(
                f"a click count is 1 to {MAX_CLICKS}, not {count!r}"
            )
        with self._lock:
            # The stop is looked at here only: the presses below
            # are a few buffered requests with no wait between, and
            # half a click is worse than a whole one.
            self._going()
            self._fake("XTestFakeMotionEvent", -1, x, y)
            for _ in range(count):
                self._fake("XTestFakeButtonEvent", button, 1)
                self._fake("XTestFakeButtonEvent", button, 0)
            self._sync()

    @_counted
    def drag(self, x1: int, y1: int, x2: int, y2: int, settle=None) -> bool:
        _xtst()
        self._point(x1, y1)
        self._point(x2, y2)
        far = max(abs(x2 - x1), abs(y2 - y1))
        steps = max(DRAG_MIN, min(DRAG_MAX, -(-far // DRAG_STEP)))
        with self._lock:
            self._going()
            self._fake("XTestFakeMotionEvent", -1, x1, y1)
            self._fake("XTestFakeButtonEvent", 1, 1)
            self._sync()
            there = False
            try:
                for i in range(1, steps + 1):
                    self._going()
                    self._fake(
                        "XTestFakeMotionEvent",
                        -1,
                        x1 + (x2 - x1) * i // steps,
                        y1 + (y2 - y1) * i // steps,
                    )
                    self._sync()
                    # A wait a close cuts short, as a
                    # rebind's settle is.
                    self._closing.wait(DRAG_PAUSE)
                self._closing.wait(DRAG_SETTLE)
                self._going()
                there = settle is None or bool(settle())
                return there
            finally:
                try:
                    if not there:
                        self._fake("XTestFakeMotionEvent", -1, x1, y1)
                        self._sync()
                        self._closing.wait(DRAG_PAUSE)
                    self._fake("XTestFakeButtonEvent", 1, 0)
                    self._sync()
                except Exception:  # noqa: BLE001
                    pass

    @_counted
    def scroll(self, x: int, y: int, amount: int) -> None:
        """Scroll `amount` notches at (x, y), positive down: X has no scroll
        event, a wheel is buttons 4 (up) and 5 (down)."""
        _xtst()
        self._point(x, y)
        if type(amount) is not int or not 0 < abs(amount) <= MAX_SCROLL:
            raise ValueError(
                f"a scroll is 1 to {MAX_SCROLL} notches either way, "
                f"not {amount!r}"
            )
        button = 5 if amount > 0 else 4
        with self._lock:
            # The stop is looked at here only: the presses below
            # are a few buffered requests with no wait between, and
            # half a click is worse than a whole one.
            self._going()
            self._fake("XTestFakeMotionEvent", -1, x, y)
            for _ in range(abs(amount)):
                self._fake("XTestFakeButtonEvent", button, 1)
                self._fake("XTestFakeButtonEvent", button, 0)
            self._sync()

    @_counted
    def backdrop(self, rgb) -> None:
        """Paint the empty screen one colour, and keep it painted."""
        r, g, b = (int(v) for v in rgb)
        if not all(0 <= v <= 255 for v in (r, g, b)):
            raise ValueError(f"a colour is three bytes, not {rgb!r}")
        x, h = _x11(), self._h()
        with self._lock:
            root = _call(x.XDefaultRootWindow, h)
            colour = _XColor(0, r * 257, g * 257, b * 257, b"\x07", b"\0")
            cmap = _call(x.XDefaultColormap, h, _call(x.XDefaultScreen, h))
            if not _call(x.XAllocColor, h, cmap, ctypes.byref(colour)):
                raise RuntimeError("X would not give the backdrop a colour")
            _call(x.XSetWindowBackground, h, root, colour.pixel)
            _call(x.XClearWindow, h, root)
            self._sync()

    @_counted
    def shape(self, xid: int) -> Shape:
        """What window `xid` says it is and how large it may be (`Shape`)."""
        _xid(xid)
        x, h = _x11(), self._h()
        longs = ctypes.sizeof(ctypes.c_long)

        def items(prop: bytes, kind: bytes) -> list[int]:
            raw = _property(
                x,
                h,
                xid,
                _call(x.XInternAtom, h, prop, 1),
                _call(x.XInternAtom, h, kind, 1),
                32,
            )
            return [
                int.from_bytes(raw[i : i + longs], "little")
                for i in range(0, len(raw or b"") - longs + 1, longs)
            ]

        with self._lock:
            kinds = []
            for atom in items(b"_NET_WM_WINDOW_TYPE", b"ATOM")[:8]:
                name = self._atom_name(atom)
                if name.startswith(_TYPE_PREFIX):
                    kinds.append(name[len(_TYPE_PREFIX) :].lower())
            owner = items(b"WM_TRANSIENT_FOR", b"WINDOW")
            hints = items(b"WM_NORMAL_HINTS", b"WM_SIZE_HINTS")
        least = most = None
        if len(hints) >= 9:
            if hints[0] & _P_MIN_SIZE:
                least = (hints[5], hints[6])
            if hints[0] & _P_MAX_SIZE:
                most = (hints[7], hints[8])
        return Shape(tuple(kinds), bool(owner and owner[0]), least, most)

    def _atom_name(self, atom: int) -> str:
        x, h = _x11(), self._h()
        if not atom:
            return ""
        raw = _call(x.XGetAtomName, h, atom)
        if not raw:
            return ""
        try:
            return ctypes.string_at(raw).decode("latin-1")
        finally:
            x.XFree(raw)

    @_counted
    def place(self, xid: int, x: int, y: int, w: int, h: int) -> None:
        """Move a top-level window to (x, y) and make it w by h."""
        _xid(xid)
        for v in (x, y, w, h):
            if type(v) is not int:
                raise ValueError(f"a place is four whole numbers, not {v!r}")
        if not (0 < w <= _MAX_EDGE and 0 < h <= _MAX_EDGE):
            raise ValueError(
                f"a window is 1 to {_MAX_EDGE} a side, not {w}×{h}"
            )
        if not (-_MAX_EDGE <= x <= _MAX_EDGE and -_MAX_EDGE <= y <= _MAX_EDGE):
            raise ValueError(f"({x}, {y}) is not a place X can put a window")
        lib, hd = _x11(), self._h()
        with self._lock:
            self._going()
            _call(lib.XMoveResizeWindow, hd, xid, x, y, w, h)
            self._sync()

    @_counted
    def raise_window(self, xid: int) -> None:
        """Put a top-level window above every other; `ValueError` naming it
        when it is not on top afterwards."""
        _xid(xid)
        x, h = _x11(), self._h()
        with self._lock:
            self._going()
            _call(x.XRaiseWindow, h, xid)
            self._sync()
            top = self.windows()
            if not top or top[-1].xid != xid:
                raise ValueError(
                    f"X did not put window {xid} on top: it was not the "
                    "top listed window when the stacking was read back"
                )

    @_counted
    def under_pointer(self) -> Window | None:
        """The listed top-level window the pointer is over, or None over the
        bare root or a window `windows()` leaves out."""
        child, _mask = self._query_pointer()
        if not child:
            return None
        return next((w for w in self.windows() if w.xid == child), None)

    def pointer(self) -> tuple[int, int] | None:
        """Where the pointer is on this screen, or None where the server does
        not say."""
        x, h = _x11(), self._h()
        root, child = ctypes.c_ulong(), ctypes.c_ulong()
        rx, ry, wx, wy = (ctypes.c_int() for _ in range(4))
        mask = ctypes.c_uint()
        ok = _call(
            x.XQueryPointer,
            h,
            _call(x.XDefaultRootWindow, h),
            ctypes.byref(root),
            ctypes.byref(child),
            ctypes.byref(rx),
            ctypes.byref(ry),
            ctypes.byref(wx),
            ctypes.byref(wy),
            ctypes.byref(mask),
        )
        return (rx.value, ry.value) if ok else None

    def _query_pointer(self) -> tuple[int, int]:
        """The root's child under the pointer (0 for none), and the keyboard's
        modifier state as the server holds it now."""
        x, h = _x11(), self._h()
        root, child = ctypes.c_ulong(), ctypes.c_ulong()
        rx, ry, wx, wy = (ctypes.c_int() for _ in range(4))
        mask = ctypes.c_uint()
        ok = _call(
            x.XQueryPointer,
            h,
            _call(x.XDefaultRootWindow, h),
            ctypes.byref(root),
            ctypes.byref(child),
            ctypes.byref(rx),
            ctypes.byref(ry),
            ctypes.byref(wx),
            ctypes.byref(wy),
            ctypes.byref(mask),
        )
        return (child.value if ok else 0), mask.value

    @_counted
    def focus(self, xid: int) -> None:
        _xid(xid)
        x, h = _x11(), self._h()
        with self._lock:
            self._going()
            _call(x.XSetInputFocus, h, xid, _REVERT_TO_PARENT, _CURRENT_TIME)
            self._sync()
            if self._focus_xid() != xid:
                raise ValueError(
                    f"window {xid} could not be given the keyboard: it is "
                    "not a mapped window on this screen"
                )

    @_counted
    def focused(self) -> Window | None:
        """The listed top-level window that holds the keyboard, or None when
        the focus is the pointer root, nothing, or a window `windows()` leaves
        out."""
        xid = self._focus_xid()
        if xid in (_NONE, _POINTER_ROOT):
            return None
        tops = {w.xid: w for w in self.windows()}
        x, h = _x11(), self._h()
        top = _call(x.XDefaultRootWindow, h)
        while xid and xid != top:
            if xid in tops:
                return tops[xid]
            xid = self._parent(xid)
        return None

    def _focus_xid(self) -> int:
        x, h = _x11(), self._h()
        win, revert = ctypes.c_ulong(), ctypes.c_int()
        _call(x.XGetInputFocus, h, ctypes.byref(win), ctypes.byref(revert))
        return win.value

    def _parent(self, xid: int) -> int:
        """The parent of `xid`, or 0 when it has none or has gone."""
        x, h = _x11(), self._h()
        root, parent = ctypes.c_ulong(), ctypes.c_ulong()
        kids = ctypes.POINTER(ctypes.c_ulong)()
        n = ctypes.c_uint()
        try:
            ok = _call(
                x.XQueryTree,
                h,
                xid,
                ctypes.byref(root),
                ctypes.byref(parent),
                ctypes.byref(kids),
                ctypes.byref(n),
            )
        finally:
            if kids:
                x.XFree(kids)
        return parent.value if ok else 0

    @_counted
    def key(self, combo: str) -> None:
        """Press a key, or a combination such as "ctrl+a" or "shift+Tab", and
        release it."""
        if not isinstance(combo, str):
            raise BadKey(f"a key is named by a string, not {combo!r}")
        _xtst()
        x = _x11()
        syms = []
        for part in combo.split("+"):
            name = _MODIFIERS.get(part.lower(), part)
            ks = (
                x.XStringToKeysym(name.encode())
                if name and name.isascii()
                else 0
            )
            if not part:
                raise BadKey(
                    f"{combo!r} has an empty key name; a literal plus sign "
                    "is spelled 'plus', as in 'ctrl+plus'"
                )
            if not ks:
                where = f" in {combo!r}" if part != combo else ""
                raise BadKey(f"no key is called {part!r}{where}")
            syms.append(ks)
        held = syms[:-1]
        with self._lock:
            pinned = (
                self._modifiers(combo.split("+")[:-1], held) if held else {}
            )
            self._strokes([(held, syms[-1])], pinned)

    def _modifiers(self, names: list[str], held: list[int]) -> dict:
        """The code to hold for each key held in a combination or `BadKey` when
        there is none."""
        lo, _per, rows = self._keymap()
        codes = self._modifier_codes()
        pinned: dict[int, int] = {}
        for name, ks in zip(names, held, strict=True):
            on = {
                lo + i
                for i, row in enumerate(rows)
                if row and row[0] == ks and lo + i not in self._held
            }
            if not on & codes:
                raise BadKey(
                    f"this screen's keyboard has no {name!r} modifier, so "
                    f"it cannot be held in {'+'.join(names)}+…"
                )
            # The code checked is the code pressed: the lowest code
            # carrying the keysym may not be the one that is a
            # modifier.
            pinned[ks] = min(on & codes)
        return pinned

    def _modifier_codes(self) -> frozenset[int]:
        """Every keycode the server's modifier map holds, any modifier."""
        x, h = _x11(), self._h()
        m = _call(x.XGetModifierMapping, h, on_gone=x.XFreeModifiermap)
        if not m:
            raise RuntimeError(
                f"display :{self.number} did not give its modifier map"
            )
        try:
            k = m.contents.max_keypermod
            return frozenset(c for c in m.contents.modifiermap[: 8 * k] if c)
        finally:
            x.XFreeModifiermap(m)

    @_counted
    def type_text(self, text: str) -> None:
        """Type `text` as a keyboard would, whatever its characters."""
        if not isinstance(text, str):
            raise TypeError(f"text is a string, not {type(text).__name__}")
        if len(text) > MAX_TEXT:
            raise ValueError(
                f"a text is at most {MAX_TEXT} characters a call, "
                f"not {len(text)}"
            )
        syms = [_char_keysym(ch) for ch in text.replace("\r\n", "\n")]
        if not syms:
            return
        _xtst()
        with self._lock:
            if self._query_pointer()[1] & _LOCK_MASK:
                raise ValueError(
                    "Caps Lock is on on this screen, so the text would not "
                    'land as written; key("Caps_Lock") turns it off'
                )
            self._strokes([((), ks) for ks in syms])

    def _keymap(self) -> tuple[int, int, list[tuple[int, ...]]]:
        """The server's keyboard map: the first keycode, the keysyms per
        keycode, and one row per keycode."""
        x, h = _x11(), self._h()
        lo, hi, per = ctypes.c_int(), ctypes.c_int(), ctypes.c_int()
        _call(x.XDisplayKeycodes, h, ctypes.byref(lo), ctypes.byref(hi))
        n = hi.value - lo.value + 1
        m = _call(
            x.XGetKeyboardMapping,
            h,
            lo.value,
            n,
            ctypes.byref(per),
            on_gone=x.XFree,
        )
        if not m:
            raise RuntimeError(
                f"display :{self.number} did not give its keyboard map"
            )
        try:
            k = per.value
            rows = [tuple(m[r * k : (r + 1) * k]) for r in range(n)]
        finally:
            x.XFree(m)
        return lo.value, k, rows

    def _bind(self, handle, code: int, row: tuple[int, ...]) -> None:
        keysyms = (ctypes.c_ulong * len(row))(*row)
        _call(
            _x11().XChangeKeyboardMapping,
            handle,
            code,
            len(row),
            keysyms,
            1,
        )

    def _strokes(
        self, strokes: list[tuple[list[int], int]], pinned: dict | None = None
    ) -> None:
        """Press each stroke in order, lending a keycode to every keysym the
        map lacks."""
        h = self._h()
        lo, per, rows = self._keymap()
        if self._spare is None:
            self._spare = [
                lo + i for i, row in enumerate(rows) if not any(row)
            ]
        # The map's own keys, leaving out the codes that are lent: what
        # a lent code means is in `_lent`, and changes inside this act.
        plain: dict[int, int] = {}
        shifted: dict[int, int] = {}
        for i, row in enumerate(rows):
            if lo + i in self._held:
                continue
            if row[0] and row[0] not in plain:
                plain[row[0]] = lo + i
            if per > 1 and row[1] and row[1] not in shifted:
                shifted[row[1]] = lo + i
        shift = plain.get(_SHIFT_L)

        def owned(ks: int) -> bool:
            return ks in plain or (ks in shifted and shift is not None)

        room = len(self._spare) + len(self._lent)
        for held, ks in strokes:
            need = {k for k in (*held, ks) if not owned(k)}
            if len(need) > room:
                raise RuntimeError(
                    f"display :{self.number} has no free key to type this on"
                )

        for i, (held, ks) in enumerate(strokes):
            self._going()
            # Esc, between strokes: the last stroke is fully up,
            # and the sync that ends every act still flushes it
            # before the raise.
            if self._interrupt.is_set():
                self._sync()
                raise Interrupted(i)
            want = list(dict.fromkeys((*held, ks)))
            try:
                for k in want:
                    if not owned(k):
                        self._lend(h, k, per, rows, lo, want)
            except Interrupted:
                self._sync()
                raise Interrupted(i) from None
            codes = []
            for k in held:
                if pinned and k in pinned:
                    codes.append(pinned[k])
                else:
                    codes.append(self._code(k, plain, shifted)[0])
            code, needs_shift = self._code(ks, plain, shifted)
            if needs_shift and shift not in codes:
                codes.append(shift)
            self._press(list(dict.fromkeys(codes)), code)
        self._sync()

    def _code(self, ks: int, plain, shifted) -> tuple[int, bool]:
        """The keycode that types `ks`, and whether shift goes with it."""
        if ks in self._lent:
            return self._lent[ks], False
        if ks in plain:
            return plain[ks], False
        return shifted[ks], True

    def _lend(self, h, ks: int, per: int, rows, lo: int, want) -> None:
        """Make sure `ks` has a lent code, binding one if it has not."""
        if ks in self._lent:
            self._lent.move_to_end(ks)
            return
        if self._spare:
            code = self._spare.pop(0)
            self._held[code] = rows[code - lo]
        else:
            old = next(k for k in self._lent if k not in want)
            code = self._lent.pop(old)
            # Flushed, then given time to be read with its old
            # meaning. The code stays in `_held` and goes back at
            # the close.
            self._sync()
            for _ in range(10):
                if self._closing.wait(_REBIND_SETTLE / 10):
                    self._going()
                if self._interrupt.is_set():
                    self._lent[old] = code
                    self._lent.move_to_end(old, last=False)
                    raise Interrupted(0)
        self._bind(h, code, ((ks, ks) + (0,) * per)[:per])
        self._lent[ks] = code
        self._sync()

    def _press(self, held: list[int], code: int) -> None:
        """Hold `held` in order, press and release `code`, and let go of what
        is held in reverse."""
        h, down = self._h(), []
        try:
            for kc in (*held, code):
                self._fake("XTestFakeKeyEvent", kc, 1)
                down.append(kc)
        finally:
            if not _is_dead(h):
                for kc in reversed(down):
                    self._fake("XTestFakeKeyEvent", kc, 0)

    def close(self) -> None:
        """Give back every borrowed keycode, then disconnect; a second close is
        nothing, and closing a Display whose server is gone only forgets it."""
        with self._calls:
            if self._closed:
                return
            self._closed = True
        self._closing.set()
        with self._calls:
            quiet = self._calls.wait_for(
                lambda: self._inflight == 0, CLOSE_WALL
            )
        # No step from here waits without a wall
        if not quiet or not self._lock.acquire(blocking=False):
            self._abandon()
            return
        try:
            handle, self._handle = self._handle, None
            held, self._held = self._held, {}
            self._lent.clear()
            self._spare = None
            if not handle:
                return
            x = _x11()
            try:
                if held and not _is_dead(handle):
                    for code, row in held.items():
                        self._bind(handle, code, row)
                    _call(x.XSync, handle, 1)
            except Gone:
                pass
            finally:
                # Whatever the restore raised, the connection
                # goes.
                _close(x, handle)
        finally:
            self._lock.release()

    def _abandon(self) -> None:
        """Give the handle up without freeing it: no restore and no
        `XCloseDisplay`, because a call may still be inside Xlib on it."""
        self._handle = None
        self._held = {}
        self._lent.clear()
        self._spare = None


def crop(w: int, h: int, rgb: bytes, box: tuple[int, int, int, int]) -> bytes:
    """The rectangle `box` (x, y, width, height) of a `w`×`h` RGB picture, row
    by row."""
    x, y, bw, bh = box
    if bw <= 0 or bh <= 0 or x < 0 or y < 0 or x + bw > w or y + bh > h:
        raise ValueError(f"{box!r} is not inside a {w}x{h} picture")
    if len(rgb) != w * h * 3:
        raise ValueError(f"{len(rgb)} bytes is not a {w}x{h} RGB image")
    view, row = memoryview(rgb), w * 3
    return b"".join(
        view[r * row + x * 3 : r * row + (x + bw) * 3]
        for r in range(y, y + bh)
    )


def png(w: int, h: int, rgb: bytes) -> bytes:
    if w <= 0 or h <= 0 or len(rgb) != w * h * 3:
        raise ValueError(f"{len(rgb)} bytes is not a {w}x{h} RGB image")

    def chunk(tag: bytes, data: bytes) -> bytes:
        return (
            struct.pack(">I", len(data))
            + tag
            + data
            + struct.pack(">I", zlib.crc32(tag + data))
        )

    view, row = memoryview(rgb), w * 3
    raw = b"".join(b"\x00" + view[r * row : (r + 1) * row] for r in range(h))
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(raw, 6))
        + chunk(b"IEND", b"")
    )
