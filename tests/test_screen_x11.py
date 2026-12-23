"""The X client: opened by cookie, proved by a token, seen without Pillow."""

from __future__ import annotations

import ctypes
import os
import secrets
import signal
import socket
import struct
import subprocess
import sys
import time
import unittest
import unittest.mock
import zlib
from contextlib import ExitStack
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_ROOT / "src"))

from tests import replhooks
from tests import screenrig  # noqa: E402
from yvsai.core.screen import x11  # noqa: E402

# A wall for the child processes below: far above what a working run takes
# (well under a second here), far below "hung".
_WALL_S = 10


def _child(script: str, *args: str, stdin: bytes = b""):
    """Run `script` in a fresh interpreter and return (process, seconds)."""
    env = screenrig.child_env()
    env["PYTHONPATH"] = os.pathsep.join([str(_ROOT), str(_ROOT / "src")])
    t0 = time.monotonic()
    p = subprocess.run(
        [sys.executable, "-c", script, *args],
        input=stdin,
        capture_output=True,
        timeout=_WALL_S * 3,
        env=env,
    )
    return p, time.monotonic() - t0


def _reap_server(stdout: bytes) -> None:
    """Stop any Xvfb a child reported starting, if it outlived the child."""
    for line in stdout.decode(errors="replace").splitlines():
        parts = line.split()
        if len(parts) != 3 or parts[0] != "server":
            continue
        pid, auth = int(parts[1]), parts[2].encode()
        try:
            argv = Path(f"/proc/{pid}/cmdline").read_bytes().split(b"\0")
        except OSError:
            continue
        if argv[0].endswith(b"Xvfb") and auth in argv:
            try:
                os.killpg(pid, signal.SIGKILL)
            except OSError:
                pass


# Kills ITS OWN server through the handle the rig holds, then asks the open
# Display everything it can be asked. One line: name=result each.
_GONE_CHILD = r"""
import secrets, sys
from tests import screenrig
from yvsai.core.screen import x11

def summary(name, value):
    if name == "windows":
        return "list"
    return "%dx%d" % value[:2]

out = []
with screenrig.bare_server() as srv:
    print("server", srv.pid, srv.auth, flush=True)
    token = secrets.token_hex(8)
    x11.set_token(srv.number, srv.cookie, token, srv.pid)
    d = x11.Display.open(srv.number, srv.cookie, token)
    if sys.argv[1] == "kill":
        srv.stop()
    for name in ("size", "windows", "capture"):
        try:
            out.append(name + "=" + summary(name, getattr(d, name)()))
        except Exception as e:
            out.append(name + "=" + type(e).__name__)
    try:
        d.close()
        d.close()
        out.append("close=ok")
    except Exception as e:
        out.append("close=" + type(e).__name__)
print(" ".join(out), flush=True)
"""

# Stops the server and closes the Display with NO call between, so the death is
# discovered inside XCloseDisplay; then opens a second server.
_CLOSE_CHILD = r"""
import secrets
from tests import screenrig
from yvsai.core.screen import x11

def mark(srv, token):
    x11.set_token(srv.number, srv.cookie, token, srv.pid)

with screenrig.bare_server() as srv:
    print("server", srv.pid, srv.auth, flush=True)
    token = secrets.token_hex(8)
    mark(srv, token)
    d = x11.Display.open(srv.number, srv.cookie, token)
    old = d._handle
    srv.stop()
    d.close()
    stale = old in x11._dead
with screenrig.bare_server() as srv:
    print("server", srv.pid, srv.auth, flush=True)
    token = secrets.token_hex(8)
    try:
        mark(srv, token)
        d = x11.Display.open(srv.number, srv.cookie, token)
        reused = d._handle == old
        second = "%dx%d" % d.size()
        d.close()
    except Exception as e:
        reused, second = "?", type(e).__name__
print("stale=%s second=%s reused=%s" % (stale, second, reused), flush=True)
"""

# A wrong cookie, the right one, the wrong one again, against a server the
# parent holds; the cookie arrives on stdin.
_REFUSED_CHILD = r"""
import sys
from yvsai.core.screen import x11

n, token = int(sys.argv[1]), sys.argv[2]
cookie = bytes.fromhex(sys.stdin.read().strip())
wrong = bytes(b ^ 0xFF for b in cookie)

def attempt(c):
    try:
        d = x11.Display.open(n, c, token)
    except ConnectionRefusedError:
        return "refused"
    try:
        return "%dx%d" % d.size()
    finally:
        d.close()

print(attempt(wrong), attempt(cookie), attempt(wrong))
"""


class TheRecordAndTheLibraries(unittest.TestCase):
    def test_the_record_is_the_wildcard_cookie(self):
        self.assertEqual(
            x11.xauth_record(b"\x01" * 16),
            b"\xff\xff\x00\x00\x00\x00\x00\x12MIT-MAGIC-COOKIE-1\x00\x10"
            + b"\x01" * 16,
        )

    def test_a_missing_library_is_named(self):
        with (
            unittest.mock.patch.dict(x11._libs, clear=True),
            unittest.mock.patch.object(
                ctypes, "CDLL", side_effect=OSError("cannot open")
            ),
        ):
            with self.assertRaisesRegex(
                x11.Missing, r"^libX11\.so\.6 is not installed$"
            ):
                x11.Display.open(1, b"\0" * 16, "abc")

    def test_a_libx11_older_than_1_7_is_refused_before_connecting(self):
        # The stand-in has the calls an open would make and lacks the
        # one 1.7 added; nothing on it may be called.
        old = unittest.mock.NonCallableMock(
            spec=["XOpenDisplay", "XSetAuthorization", "XInitThreads"]
        )
        with unittest.mock.patch.dict(
            x11._libs, {"libX11.so.6": old}, clear=True
        ):
            with self.assertRaisesRegex(x11.Missing, r"libX11 1\.7 or later"):
                x11.Display.open(1, b"\0" * 16, "abc")
            with self.assertRaisesRegex(x11.Missing, r"libX11 1\.7 or later"):
                x11.set_token(1, b"\0" * 16, "abc", 1)
        old.XOpenDisplay.assert_not_called()
        old.XSetAuthorization.assert_not_called()

    def test_a_death_mid_run_stops_the_run_inside_open(self):
        x = _fake_x11()
        x.XInternAtom.side_effect = _dies_on_first(x, 5)
        with _using(x):
            with self.assertRaises(x11.Gone):
                x11.Display.open(1, b"\0" * 16, "abc")
        self.assertEqual(x.XInternAtom.call_count, 1)
        x.XGetWindowProperty.assert_not_called()
        x.XCloseDisplay.assert_not_called()

    def test_a_death_mid_run_stops_the_run_inside_set_token(self):
        x = _fake_x11()
        x.XInternAtom.side_effect = _dies_on_first(x, 5)
        # A real unix socket for the peer check, whose peer is this
        # process
        a, b = socket.socketpair()
        self.addCleanup(a.close)
        self.addCleanup(b.close)
        x.XConnectionNumber.return_value = a.fileno()
        with _using(x):
            with self.assertRaises(x11.Gone):
                x11.set_token(1, b"\0" * 16, "abc", os.getpid())
        self.assertEqual(x.XInternAtom.call_count, 1)
        x.XChangeProperty.assert_not_called()
        x.XSync.assert_not_called()
        x.XCloseDisplay.assert_not_called()

    def test_a_death_in_the_last_call_of_a_run_is_not_an_answer(self):
        x = _fake_x11()
        x.XSync.side_effect = _dies_on_first(x, 1)
        a, b = socket.socketpair()
        self.addCleanup(a.close)
        self.addCleanup(b.close)
        x.XConnectionNumber.return_value = a.fileno()
        with _using(x):
            with self.assertRaises(x11.Gone):
                x11.set_token(1, b"\0" * 16, "abc", os.getpid())
        x.XCloseDisplay.assert_not_called()

    def test_a_death_mid_run_stops_the_run_inside_a_title(self):
        x = _fake_x11()
        x.XInternAtom.side_effect = _dies_on_first(x, 5)
        with _using(x):
            d = x11.Display(_HANDLE, 1, _proof=x11._PROVEN)
            with self.assertRaises(x11.Gone):
                d._title(77)
        self.assertEqual(x.XInternAtom.call_count, 1)
        x.XGetWindowProperty.assert_not_called()
        x.XFetchName.assert_not_called()

    def test_a_capture_refuses_colour_it_cannot_read(self):
        bgrx = (0xFF0000, 0xFF00, 0xFF)
        for depth, masks in (
            (30, (0x3FF00000, 0xFFC00, 0x3FF)),  # ten bits a channel
            (24, (0x0FF00000, 0xFF00, 0xFF)),  # a mask off a byte
            (24, (0, 0xFF00, 0xFF)),  # no red at all
        ):
            with self.subTest(depth=depth, masks=masks):
                x, buf = _fake_x11(), (ctypes.c_ubyte * 4)(1, 2, 3, 0)
                x.XGetImage.return_value = _image(buf, depth, masks)
                with _using(x):
                    d = x11.Display(_HANDLE, 1, _proof=x11._PROVEN)
                    with self.assertRaisesRegex(RuntimeError, "cannot read"):
                        d.capture()
                x.XDestroyImage.assert_called_once()
        x, buf = _fake_x11(), (ctypes.c_ubyte * 4)(0x30, 0x20, 0x10, 0)
        x.XGetImage.return_value = _image(buf, 24, bgrx)
        with _using(x):
            d = x11.Display(_HANDLE, 1, _proof=x11._PROVEN)
            self.assertEqual(d.capture(), (1, 1, b"\x10\x20\x30"))

    def test_png_rejects_pixels_that_are_not_the_size_given(self):
        with self.assertRaises(ValueError):
            x11.png(2, 2, b"\0" * 11)


class TheDisplayIsOurs(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        screenrig.need("Xvfb")

    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.srv = stack.enter_context(screenrig.bare_server())
        self.n, self.cookie = self.srv
        self.token = secrets.token_hex(16)
        x11.set_token(self.n, self.cookie, self.token, self.srv.pid)

    def opened(self):
        d = x11.Display.open(self.n, self.cookie, self.token)
        self.addCleanup(d.close)
        return d

    def test_the_right_cookie_opens_and_the_wrong_one_does_not(self):
        # In a child, because a refused cookie makes the X client
        # library write the server's refusal to stderr.
        p, _ = _child(
            _REFUSED_CHILD,
            str(self.n),
            self.token,
            stdin=self.cookie.hex().encode(),
        )
        self.assertEqual(p.returncode, 0, p.stderr.decode(errors="replace"))
        self.assertEqual(
            p.stdout.decode().split("\n")[-2], "refused 640x480 refused"
        )

    def test_opening_leaves_the_environment_alone(self):
        before = dict(os.environ)
        x11.Display.open(self.n, self.cookie, self.token).close()
        self.assertEqual(dict(os.environ), before)

    def test_a_server_without_our_token_is_refused(self):
        with screenrig.bare_server() as srv:  # no set_token
            n, cookie = srv
            with self.assertRaises(x11.NotOurs):
                x11.Display.open(n, cookie, "abc")
            # Another screen's token is not ours either.
            x11.set_token(n, cookie, "abd", srv.pid)
            with self.assertRaises(x11.NotOurs):
                x11.Display.open(n, cookie, "abc")
            # The control: the same server, with the token it now
            # carries, opens
            x11.Display.open(n, cookie, "abd").close()

    def test_the_token_outlives_the_connection_that_set_it(self):
        # Xvfb resets when its last client disconnects and the reset
        # wipes the root window's properties
        with screenrig.bare_server() as srv:
            n, cookie = srv
            x11.set_token(n, cookie, "kept", srv.pid)
            x11.Display.open(n, cookie, "kept").close()
            x11.Display.open(n, cookie, "kept").close()

    def test_the_token_is_written_only_to_the_server_we_started(self):
        # The user's own X session admits a local client whatever
        # cookie it sends, so a wrong number at marking time would put
        # the token on their root window.
        with screenrig.bare_server() as srv:
            with self.assertRaisesRegex(x11.NotOurs, "nothing was written"):
                x11.set_token(srv.number, srv.cookie, "mine", os.getpid())
            with self.assertRaises(x11.NotOurs):
                x11.Display.open(srv.number, srv.cookie, "mine")
            # The control: the right pid marks it, and then it
            # opens.
            x11.set_token(srv.number, srv.cookie, "mine", srv.pid)
            x11.Display.open(srv.number, srv.cookie, "mine").close()

    def test_a_longer_value_that_starts_with_the_token_is_not_it(self):
        with screenrig.bare_server() as srv:
            x11.set_token(srv.number, srv.cookie, "abcd", srv.pid)
            with self.assertRaises(x11.NotOurs):
                x11.Display.open(srv.number, srv.cookie, "abc")
            x11.Display.open(srv.number, srv.cookie, "abcd").close()

    def test_the_right_bytes_under_another_type_are_not_the_token(self):
        with screenrig.bare_server() as srv:
            _write_root(srv, b"abc", b"STRING")
            with self.assertRaises(x11.NotOurs):
                x11.Display.open(srv.number, srv.cookie, "abc")
            # The control: the same bytes as UTF8_STRING are the
            # token.
            _write_root(srv, b"abc", b"UTF8_STRING")
            x11.Display.open(srv.number, srv.cookie, "abc").close()

    def test_an_empty_token_proves_nothing(self):
        with screenrig.bare_server() as (n, cookie):
            with self.assertRaises(ValueError):
                x11.Display.open(n, cookie, "")
            with self.assertRaises(ValueError):
                x11.set_token(n, cookie, "", 1)

    def test_a_display_cannot_be_made_without_the_check(self):
        with self.assertRaises(TypeError):
            x11.Display(1, self.n)

    def test_capture_is_the_screens_size_and_png_round_trips(self):
        d = self.opened()
        w, h, rgb = d.capture()
        self.assertEqual((w, h), (640, 480))
        self.assertEqual(len(rgb), w * h * 3)
        data = x11.png(w, h, rgb)
        self.assertEqual(data[:8], b"\x89PNG\r\n\x1a\n")
        self.assertEqual(_decoded(data), (w, h, rgb))

    def test_a_capture_has_its_channels_in_order(self):
        p = screenrig.plain_window(self.n, self.cookie, "red")
        self.addCleanup(screenrig.stop, p)
        d = self.opened()
        self.assertIsNotNone(
            screenrig.wait_for(lambda: screenrig.by_title(d, "red"))
        )
        x, y, ww, wh = screenrig.PLAIN_PLACE

        def pixel():
            w, _, rgb = d.capture()
            i = ((y + wh // 2) * w + x + ww // 2) * 3
            return tuple(rgb[i : i + 3])

        self.assertEqual(
            screenrig.wait_for(lambda: pixel() == screenrig.PLAIN_RGB),
            True,
        )

    def test_an_old_programs_title_is_read_from_wm_name(self):
        # The other half of the title test below: a window that sets
        # only the pre-UTF-8 WM_NAME, as an old X program does.
        p = screenrig.plain_window(
            self.n, self.cookie, "old style", legacy=True
        )
        self.addCleanup(screenrig.stop, p)
        d = self.opened()
        win = screenrig.wait_for(lambda: screenrig.by_title(d, "old style"))
        self.assertIsNotNone(win)
        self.assertEqual((win.x, win.y, win.w, win.h), screenrig.PLAIN_PLACE)

    def test_a_mapped_window_is_listed_with_its_title_and_place(self):
        title = "plain 執事 window"
        p = screenrig.plain_window(self.n, self.cookie, title)
        self.addCleanup(screenrig.stop, p)
        d = self.opened()
        win = screenrig.wait_for(lambda: screenrig.by_title(d, title))
        self.assertIsNotNone(win)
        self.assertEqual((win.x, win.y, win.w, win.h), screenrig.PLAIN_PLACE)
        self.assertGreater(win.xid, 0)
        # And a window that has gone is no longer listed.
        screenrig.stop(p)
        self.assertTrue(
            screenrig.wait_for(lambda: screenrig.by_title(d, title) is None)
        )


class AServerThatGoesIsAnException(unittest.TestCase):
    """The screen's server dying under an open Display ends a call, not this
    program."""

    @classmethod
    def setUpClass(cls):
        screenrig.need("Xvfb")

    def run_child(self, mode):
        p, took = _child(_GONE_CHILD, mode)
        self.addCleanup(_reap_server, p.stdout)
        return p, took

    def test_every_call_raises_gone_and_the_process_lives(self):
        p, took = self.run_child("kill")
        self.assertEqual(p.returncode, 0, p.stderr.decode(errors="replace"))
        self.assertLess(took, _WALL_S)
        self.assertEqual(
            p.stdout.decode().split("\n")[-2],
            "size=Gone windows=Gone capture=Gone close=ok",
        )

    def test_a_server_that_dies_inside_close_leaves_nothing_behind(self):
        p, took = _child(_CLOSE_CHILD)
        self.addCleanup(_reap_server, p.stdout)
        self.assertEqual(p.returncode, 0, p.stderr.decode(errors="replace"))
        self.assertLess(took, _WALL_S)
        line = p.stdout.decode().split("\n")[-2]
        self.assertTrue(line.startswith("stale=False second=640x480 "), line)

    def test_the_control_a_live_server_answers(self):
        p, took = self.run_child("live")
        self.assertEqual(p.returncode, 0, p.stderr.decode(errors="replace"))
        self.assertLess(took, _WALL_S)
        self.assertEqual(
            p.stdout.decode().split("\n")[-2],
            "size=640x480 windows=list capture=640x480 close=ok",
        )


_HANDLE = 0x5EED


def _fake_x11():
    """A stand-in libX11 for what a real server cannot be made to do on cue:
    die between two calls of one run, or describe pixels this module cannot
    read."""
    names = [
        "XSetIOErrorExitHandler",
        "XSetAuthorization",
        "XOpenDisplay",
        "XCloseDisplay",
        "XConnectionNumber",
        "XDefaultScreen",
        "XDefaultRootWindow",
        "XDisplayWidth",
        "XDisplayHeight",
        "XInternAtom",
        "XChangeProperty",
        "XGetWindowProperty",
        "XSync",
        "XFree",
        "XGetImage",
        "XDestroyImage",
        "XQueryTree",
        "XGetWindowAttributes",
        "XFetchName",
    ]
    x = unittest.mock.NonCallableMock(spec=names)
    for name in names:
        setattr(x, name, unittest.mock.Mock(return_value=0))
    x.XOpenDisplay.return_value = _HANDLE
    x.XDefaultRootWindow.return_value = 1
    x.XDisplayWidth.return_value = 1
    x.XDisplayHeight.return_value = 1
    return x


def _dies_on_first(x, value):
    """A side effect that reports the server gone during the first call, the
    way Xlib's I/O error handler does, and returns `value`."""

    def effect(handle, *args):
        x11._on_io_error(handle)
        return value

    return effect


def _using(x):
    """Put the stand-in where `_x11()` finds it, with a `_dead` of its own, so
    a handle marked here is nobody else's."""
    stack = ExitStack()
    stack.enter_context(
        unittest.mock.patch.dict(x11._libs, {"libX11.so.6": x}, clear=True)
    )
    stack.enter_context(unittest.mock.patch.object(x11, "_dead", set()))
    return stack


def _image(buf, depth, masks):
    """A one-pixel XImage description over `buf`, little-endian, 32 bpp."""
    r, g, b = masks
    im = x11._XImage(
        width=1,
        height=1,
        data=ctypes.cast(buf, ctypes.c_void_p),
        byte_order=0,
        depth=depth,
        bytes_per_line=4,
        bits_per_pixel=32,
        red_mask=r,
        green_mask=g,
        blue_mask=b,
    )
    _image.keep.append((im, buf))
    return ctypes.pointer(im)


_image.keep = []


def _write_root(srv, value: bytes, kind: bytes) -> None:
    """Write `value` as `_YVSAI_SCREEN` of type `kind` on `srv`'s root,
    straight through Xlib, so a test can put there what `set_token` never
    would."""
    x = x11._x11()
    h = x11._connect(x, srv.number, srv.cookie)
    try:
        x.XChangeProperty(
            h,
            x.XDefaultRootWindow(h),
            x.XInternAtom(h, x11.TOKEN_ATOM.encode(), 0),
            x.XInternAtom(h, kind, 0),
            8,
            0,
            value,
            len(value),
        )
        x.XSync(h, 0)
    finally:
        x.XCloseDisplay(h)


def _decoded(data: bytes) -> tuple[int, int, bytes]:
    """Read back the PNG `x11.png` writes: one IHDR, one IDAT, no filter."""
    pos, w, h, idat = 8, 0, 0, b""
    while pos < len(data):
        (length,) = struct.unpack(">I", data[pos : pos + 4])
        tag = data[pos + 4 : pos + 8]
        body = data[pos + 8 : pos + 8 + length]
        (crc,) = struct.unpack(
            ">I", data[pos + 8 + length : pos + 12 + length]
        )
        assert crc == zlib.crc32(tag + body), tag
        if tag == b"IHDR":
            w, h = struct.unpack(">II", body[:8])
            assert body[8:] == b"\x08\x02\x00\x00\x00", body[8:]
        elif tag == b"IDAT":
            idat += body
        pos += 12 + length
    raw = zlib.decompress(idat)
    stride = w * 3 + 1
    assert all(raw[r * stride] == 0 for r in range(h))
    return (
        w,
        h,
        b"".join(raw[r * stride + 1 : (r + 1) * stride] for r in range(h)),
    )


def setUpModule():  # noqa: N802
    """The session hooks and the screen's stop flag as they are at import,
    whatever sorted before this module (`tests/replhooks.py`)."""
    replhooks.pristine()


if __name__ == "__main__":
    unittest.main()
