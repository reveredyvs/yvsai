"""`/screen watch`: a view-only window onto the private screen."""

from __future__ import annotations

import ast
import contextlib
import ctypes
import inspect
import json
import os
import secrets
import signal
import subprocess
import time
import unittest
from unittest import mock

from tests import SLACK
from tests import replhooks
from tests import screenrig
from tests.test_screen_host import _Screens
from yvsai.core.screen import private, viewer, watch, x11


def setUpModule():  # noqa: N802
    """The session hooks as they are at import, whatever sorted before this
    module (`tests/replhooks.py`)."""
    replhooks.pristine()


class PaintingPixels(unittest.TestCase):
    """RGB in, the bytes the target's own format wants out."""

    RGB = bytes((255, 0, 0, 0, 255, 0, 0, 0, 255, 255, 255, 255))  # r g b w

    def lay(self, bits, masks, line=None, msb=False, w=4):
        return viewer.Layout(
            bits, line if line is not None else w * bits // 8, msb, masks
        )

    def test_the_common_case_is_blue_first_in_four_bytes(self):
        out = viewer.paint(
            4, 1, self.RGB, self.lay(32, (0xFF0000, 0xFF00, 0xFF))
        )
        self.assertEqual(
            out,
            bytes(
                (0, 0, 255, 0, 0, 255, 0, 0, 255, 0, 0, 0, 255, 255, 255, 0)
            ),
        )

    def test_most_significant_byte_first_turns_each_pixel_round(self):
        out = viewer.paint(
            4, 1, self.RGB, self.lay(32, (0xFF0000, 0xFF00, 0xFF), msb=True)
        )
        self.assertEqual(out[:8], bytes((0, 255, 0, 0, 0, 0, 255, 0)))

    def test_red_and_blue_the_other_way_round(self):
        out = viewer.paint(
            4, 1, self.RGB, self.lay(32, (0xFF, 0xFF00, 0xFF0000))
        )
        self.assertEqual(out[:8], bytes((255, 0, 0, 0, 0, 255, 0, 0)))

    def pixels(self, out, size):
        return [
            int.from_bytes(out[i : i + size], "little")
            for i in range(0, len(out), size)
        ]

    def test_sixteen_bits_is_five_six_five(self):
        out = viewer.paint(
            4, 1, self.RGB, self.lay(16, (0xF800, 0x07E0, 0x001F))
        )
        self.assertEqual(self.pixels(out, 2), [0xF800, 0x07E0, 0x001F, 0xFFFF])

    def test_a_mid_grey_keeps_its_top_bits(self):
        out = viewer.paint(
            1,
            1,
            bytes((128, 128, 128)),
            self.lay(16, (0xF800, 0x07E0, 0x1F), w=1),
        )
        (px,) = self.pixels(out, 2)
        self.assertEqual((px >> 11, (px >> 5) & 63, px & 31), (16, 32, 16))

    def test_ten_bits_a_channel_reaches_full_white(self):
        masks = (0x3FF00000, 0x000FFC00, 0x000003FF)
        out = viewer.paint(4, 1, self.RGB, self.lay(32, masks))
        self.assertEqual(
            self.pixels(out, 4),
            [0x3FF00000, 0x000FFC00, 0x000003FF, 0x3FFFFFFF],
        )

    def test_three_byte_pixels_and_a_padded_row(self):
        # Two pixels a row, three bytes each, rows padded to eight.
        rgb = bytes((1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12))
        out = viewer.paint(
            2, 2, rgb, self.lay(24, (0xFF0000, 0xFF00, 0xFF), line=8, w=2)
        )
        self.assertEqual(
            out,
            bytes((3, 2, 1, 6, 5, 4, 0, 0, 9, 8, 7, 12, 11, 10, 0, 0)),
        )

    def test_a_full_screen_is_painted_in_well_under_a_frame(self):
        w, h = private.SIZE
        rgb = (bytes(range(256)) * (w * h * 3 // 256 + 1))[: w * h * 3]
        for lay in (
            self.lay(32, (0xFF0000, 0xFF00, 0xFF), w=w),
            self.lay(16, (0xF800, 0x07E0, 0x1F), w=w),
        ):
            t0 = time.monotonic()
            out = viewer.paint(w, h, rgb, lay)
            self.assertLess(time.monotonic() - t0, 0.5 * SLACK)
            self.assertEqual(len(out), lay.line * h)

    def test_colours_that_are_not_three_runs_of_bits_are_refused(self):
        for masks in ((0, 0, 0), (0xFF0000, 0, 0xFF), (0x5, 0xFF00, 0xFF0000)):
            with (
                self.subTest(masks=masks),
                self.assertRaises(viewer.CannotDraw),
            ):
                viewer.paint(4, 1, self.RGB, self.lay(32, masks))

    def test_a_pixel_size_that_is_not_whole_bytes_is_refused(self):
        with self.assertRaises(viewer.CannotDraw):
            viewer.paint(4, 1, self.RGB, self.lay(12, (0xF00, 0xF0, 0xF)))


class FittingThePersonsScreen(unittest.TestCase):
    """A 1280×800 screen does not fit every display it is watched on, and a
    window larger than the screen is one whose edge is off it."""

    def test_a_screen_with_room_is_shown_whole(self):
        self.assertEqual(viewer.fit(1280, 800, 1920, 1080), 1)

    def test_one_too_small_gets_a_half(self):
        self.assertEqual(viewer.fit(1280, 800, 1366, 768), 2)

    def test_and_a_smaller_one_a_third(self):
        self.assertEqual(viewer.fit(1280, 800, 640, 480), 3)

    def test_it_stops_somewhere(self):
        self.assertEqual(viewer.fit(1280, 800, 10, 10), viewer.MAX_SHRINK)

    def test_shrinking_averages_each_block(self):
        rgb = bytes(
            (10, 0, 7, 20, 0, 7, 100, 0, 7, 100, 0, 7)
            + (30, 0, 7, 40, 0, 7, 100, 0, 7, 100, 0, 7)
        )
        self.assertEqual(
            viewer.shrink(4, 2, rgb, 2), (2, 1, bytes((25, 0, 7, 100, 0, 7)))
        )

    def test_a_flat_colour_stays_itself_to_the_last_level(self):
        """White is not dimmed to 252 by four quarters rounded down, and the
        blocks cut short by the right and bottom edges are the colour of what
        is in them."""
        for n in (2, 3, 5):
            for v in (0, 1, 127, 128, 254, 255):
                w2, h2, out = viewer.shrink(5, 4, bytes((v,)) * 60, n)
                self.assertEqual((w2, h2), (-(-5 // n), -(-4 // n)))
                self.assertEqual(out, bytes((v,)) * (w2 * h2 * 3), (n, v))

    def test_a_whole_screen_is_shrunk_in_well_under_a_frame(self):
        w, h = private.SIZE
        rgb = (bytes(range(256)) * (w * h * 3 // 256 + 1))[: w * h * 3]
        for n in (2, 3):
            t0 = time.monotonic()
            viewer.shrink(w, h, rgb, n)
            self.assertLess(time.monotonic() - t0, 0.5 * SLACK, n)

    def test_by_one_is_the_picture_itself(self):
        self.assertEqual(viewer.shrink(2, 1, b"abcdef", 1), (2, 1, b"abcdef"))


# Every call the helper may make on the PERSON's display.
ALLOWED = {
    "XOpenDisplay",
    "XCloseDisplay",
    "XDefaultScreen",
    "XRootWindow",
    "XDisplayWidth",
    "XDisplayHeight",
    "XDefaultVisual",
    "XDefaultDepth",
    "XBlackPixel",
    "XCreateSimpleWindow",
    "XStoreName",
    "XInternAtom",
    "XSetWMProtocols",
    "XSetWMHints",
    "XSetWMNormalHints",
    "XChangeProperty",
    "XSelectInput",
    "XMapWindow",
    "XCreateGC",
    "XCreateImage",
    "XPutImage",
    "XCreatePixmap",
    "XFreePixmap",
    "XClearWindow",
    "XPending",
    "XNextEvent",
    "XFlush",
}


def _has_render() -> bool:
    """Whether this machine has the library the viewer scales through."""
    import ctypes.util

    try:
        ctypes.CDLL(ctypes.util.find_library("Xrender") or "libXrender.so.1")
    except OSError:
        return False
    return True


RENDER = _has_render()
ALLOWED_RENDER = {
    "XRenderQueryExtension",
    "XRenderFindVisualFormat",
    "XRenderCreatePicture",
    "XRenderFreePicture",
    "XRenderSetPictureTransform",
    "XRenderSetPictureFilter",
    "XRenderComposite",
}
# What sends input, moves the pointer, takes the keyboard or forges an event,
# by any name Xlib or its extensions give it.
_INPUT = (
    "XTest",
    "XWarp",
    "XGrab",
    "XSendEvent",
    "XSetInputFocus",
    "XIWarp",
    "XIGrab",
    "XISet",
    "XISelect",
)


class ViewOnlyIsTheCode(unittest.TestCase):
    def setUp(self):
        self.src = inspect.getsource(viewer)
        self.tree = ast.parse(self.src)

    def test_the_calls_on_the_persons_display_are_the_table(self):
        self.assertEqual(set(viewer._TARGET), ALLOWED)
        self.assertEqual(set(viewer._RENDER), ALLOWED_RENDER)

    def test_none_of_them_is_an_input_call(self):
        for name in (*viewer._TARGET, *viewer._RENDER):
            for bad in _INPUT:
                self.assertFalse(name.startswith(bad), name)

    def test_the_source_names_no_input_call_at_all(self):
        code = "\n".join(
            ln
            for ln in self.src.splitlines()
            if not ln.lstrip().startswith("#")
        )
        code = code.replace(ast.get_docstring(self.tree) or "", "")
        for bad in ("XTest", "XWarpPointer", "XGrab", "XSendEvent"):
            self.assertNotIn(bad, code)

    def test_what_it_selects_is_exposure_and_structure_and_nothing_else(self):
        # ExposureMask and StructureNotifyMask, from X.h.
        self.assertEqual(viewer._EVENTS, (1 << 15) | (1 << 17))
        for bit in (0, 1, 2, 3, 4, 5, 6, 13):  # keys, buttons, motion
            self.assertFalse(viewer._EVENTS & (1 << bit))

    def test_the_library_is_reached_through_the_table_and_no_other_way(self):
        """`_target()` hands back an object holding the table's functions;
        nothing else in the module may hold the library."""
        holders = [
            f.name
            for f in ast.walk(self.tree)
            if isinstance(f, ast.FunctionDef)
            and any(
                isinstance(n, ast.Attribute) and n.attr in ("CDLL", "_lib")
                for n in ast.walk(f)
            )
        ]
        self.assertEqual(holders, ["_target"])

        def held(got):
            return {n for n in vars(got) if n.startswith("X")}

        # Two libraries now, and still one holder: with the second, the
        # two tables and nothing more; without it, the first alone.
        got = viewer._target()
        self.assertIs(got.smooth, RENDER)
        self.assertEqual(
            held(got), ALLOWED | (ALLOWED_RENDER if RENDER else set())
        )
        got = viewer._target(False)
        self.assertFalse(got.smooth)
        self.assertEqual(held(got), ALLOWED)

    def test_a_machine_without_the_second_library_holds_the_first(self):
        import ctypes.util

        with mock.patch.object(
            ctypes.util, "find_library", return_value="libno-such-render.so"
        ):
            got = viewer._target()
        self.assertFalse(got.smooth)
        self.assertEqual({n for n in vars(got) if n.startswith("X")}, ALLOWED)

    def test_the_private_display_is_opened_read_and_closed(self):
        """Through `x11.Display`, whose every input method is an attribute this
        module never names."""
        used = {
            n.attr for n in ast.walk(self.tree) if isinstance(n, ast.Attribute)
        }
        sends = {
            "move",
            "click",
            "drag",
            "scroll",
            "key",
            "type_text",
            "focus",
            "raise_window",
            "set_token",
            "_fake",
            "_press",
        }
        self.assertEqual(used & sends, set())
        # The control: those are real methods, or this proves nothing.
        for name in sends - {"set_token"}:
            self.assertTrue(hasattr(x11.Display, name), name)
        self.assertTrue({"open", "capture", "size", "pointer"} <= used)


class TheSuiteHasNoDisplayToReach(unittest.TestCase):
    """`/screen watch` is the first code here that opens a window on the
    display the environment names."""

    def test_the_display_variables_are_gone(self):
        for k in ("DISPLAY", "WAYLAND_DISPLAY", "XAUTHORITY"):
            self.assertNotIn(k, os.environ)

    def test_so_there_is_no_display_of_the_persons(self):
        self.assertIsNone(watch.persons_display())

    def test_and_asking_to_watch_starts_nothing(self):
        self.addCleanup(watch.forget)
        with mock.patch.object(
            subprocess, "Popen", side_effect=AssertionError("spawned")
        ):
            said = watch.on()
        self.assertIn("no display", said)
        self.assertFalse(watch.wanted())

    def test_the_seam_reads_the_terminals_own_display(self):
        with mock.patch.dict(os.environ, {"DISPLAY": " :7 "}):
            self.assertEqual(watch.persons_display(), ":7")
        with mock.patch.dict(os.environ, {"DISPLAY": ""}):
            self.assertIsNone(watch.persons_display())


def viewers_window(d):
    return next((w for w in d.windows() if viewer.TITLE in w.title), None)


def _raw_pixel(d, x0: int, y0: int) -> tuple[int, int]:
    x, h = x11._x11(), d._h()
    root = x.XDefaultRootWindow(h)
    img = x.XGetImage(h, root, x0, y0, 1, 1, x11._ALL_PLANES, x11._ZPIXMAP)
    assert img, "no image"
    try:
        im = img.contents
        size = im.bits_per_pixel // 8
        order = "big" if im.byte_order == x11._MSB_FIRST else "little"
        return im.bits_per_pixel, int.from_bytes(
            ctypes.string_at(im.data, size), order
        )
    finally:
        x.XDestroyImage(img)


def flush(x, hd) -> None:
    """`XFlush` with its argument declared: undeclared, ctypes passes the
    display as a C int, and half a pointer is a segmentation fault."""
    x.XFlush.argtypes = [ctypes.c_void_p]
    x.XFlush(hd)


def forget_size() -> None:
    """No window size kept: every process of a run shares one throwaway home,
    and the size a window was left at is the size the next opens at."""
    from yvsai import paths

    paths.screen_view_file().unlink(missing_ok=True)
    watch._size = watch._UNREAD


def unremembered(test: unittest.TestCase) -> None:
    """No size kept from an earlier test, and none left for a later one."""
    forget_size()
    test.addCleanup(forget_size)


class _Watching(_Screens):
    """A private screen, and a second throwaway server standing where the
    user's display would."""

    DEPTH = "640x480x24"
    # More of the stand-in server's own flags.
    FLAGS: tuple[str, ...] = ()

    def setUp(self):
        unremembered(self)
        super().setUp()
        self.addCleanup(watch.forget)

    def standin(self, stack):
        srv = stack.enter_context(
            screenrig.bare_server(screen=self.DEPTH, extra=self.FLAGS)
        )
        token = secrets.token_hex(8)
        x11.set_token(srv.number, srv.cookie, token, srv.pid)
        d = x11.Display.open(srv.number, srv.cookie, token)
        stack.callback(d.close)
        stack.enter_context(
            mock.patch.dict(
                os.environ,
                {"DISPLAY": f":{srv.number}", "XAUTHORITY": srv.auth},
            )
        )
        return srv, d

    def both(self, stack, state="no_namespace"):
        stack.enter_context(screenrig.force(state))
        s = stack.enter_context(self.started())
        stack.enter_context(mock.patch.object(private, "_current", s))
        srv, d = self.standin(stack)
        return s, srv, d

    def window(self, d):
        """The viewer's window on `d`."""
        return screenrig.wait_for(lambda: viewers_window(d))

    def shown(self, d, win) -> bytes:
        w, h, rgb = d.capture()
        return x11.crop(w, h, rgb, (win.x, win.y, win.w, win.h))

    def resize(self, d, win, w: int, h: int):
        """Resize the viewer's window as a window manager would, and wait for
        it to take the size."""
        x, hd = x11._x11(), d._h()
        x.XResizeWindow.argtypes = [
            ctypes.c_void_p,
            ctypes.c_ulong,
            ctypes.c_uint,
            ctypes.c_uint,
        ]
        x.XResizeWindow(hd, win.xid, w, h)
        flush(x, hd)
        got = screenrig.wait_for(
            lambda: (
                (now := viewers_window(d)) and (now.w, now.h) == (w, h) and now
            )
        )
        self.assertTrue(got, "the window did not take the size")
        return got

    def third(self, d, win):
        """The window at a whole third of the screen, where what it shows is
        `shrink` pixel for pixel."""
        return self.resize(
            d, win, -(-private.SIZE[0] // 3), -(-private.SIZE[1] // 3)
        )

    def expected(self, s, n: int = 1) -> bytes:
        """What a window at one `n`th shows of the screen as it stands: its
        picture with the pointer drawn in, averaged."""
        w, h, rgb = s.display.capture()
        rgb = viewer.mark_up(w, h, rgb, n, s.display.pointer())
        return viewer.shrink(w, h, rgb, n)[2]


class AWindowOntoTheScreen(_Watching):
    def test_it_shows_what_the_screen_shows_and_follows_it(self):
        for state in ("fenced", "no_namespace"):
            if state in screenrig.buildable():
                with self.subTest(state):
                    self.follows(state)

    def follows(self, state):
        forget_size()
        with contextlib.ExitStack() as stack:
            s, srv, d = self.both(stack, state)
            said = watch.on()
            self.assertIn("view-only window", said)
            self.assertTrue(watch.wanted() and watch.showing())
            win = self.window(d)
            self.assertTrue(win, "no viewer window on the stand-in")
            third = (-(-private.SIZE[0] // 3), -(-private.SIZE[1] // 3))
            if RENDER:
                # Scaled, it need not be a whole fraction: the
                # largest window of the screen's shape inside
                # nine tenths of a 640×480 display.
                self.assertEqual((win.w, win.h), (576, 360))
                self.assertIn("fitted to your display", said)
                # At a whole third it is `shrink`, pixel for
                # pixel.
                win = self.resize(d, win, *third)
            else:
                self.assertEqual((win.w, win.h), third)
                self.assertIn("a third", said)

            def same():
                return self.shown(d, win) == self.expected(s, 3)

            self.assertTrue(screenrig.wait_for(same, 5))
            screenrig.plain_window(s.number, s.cookie, "seen")
            self.assertTrue(
                screenrig.wait_for(
                    lambda: screenrig.by_title(s.display, "seen")
                )
            )
            self.assertTrue(screenrig.wait_for(same, 5))
            # And what is shown has the red window in it.
            x0, y0, ww, hh = screenrig.PLAIN_PLACE
            px = self.shown(d, win)
            at = ((y0 + hh // 2) // 3) * win.w + (x0 + ww // 2) // 3
            self.assertEqual(
                px[at * 3 : at * 3 + 3], bytes(screenrig.PLAIN_RGB)
            )
            self.assertEqual(watch.off(), "stopped watching")
            self.assertFalse(watch.showing() or watch.wanted())

    def test_nothing_done_to_the_window_reaches_the_screen(self):
        with contextlib.ExitStack() as stack:
            s, srv, d = self.both(stack)
            watch.on()
            win = self.window(d)
            screenrig.plain_window(s.number, s.cookie, "there")
            self.assertTrue(
                screenrig.wait_for(
                    lambda: screenrig.by_title(s.display, "there")
                )
            )
            s.display.move(600, 400)
            before = (s.display._query_pointer(), s.display._focus_xid())
            d.click(win.x + 50, win.y + 50)
            d.click(win.x + 60, win.y + 40, button=3)
            d.focus(win.xid)
            d.type_text("typed at the viewer")
            d.scroll(win.x + 50, win.y + 50, 3)
            time.sleep(0.5)
            self.assertEqual(
                (s.display._query_pointer(), s.display._focus_xid()), before
            )
            self.assertTrue(watch.showing())

    def test_the_window_asks_for_no_keyboard(self):
        with contextlib.ExitStack() as stack:
            s, srv, d = self.both(stack)
            watch.on()
            win = self.window(d)
            x, h = x11._x11(), d._h()

            def prop(name, kind):
                atom = x.XInternAtom(h, name.encode(), True)
                return x11._property(x, h, win.xid, atom, kind, 32)

            longs = ctypes.sizeof(ctypes.c_long)

            def at(raw, i):
                return int.from_bytes(
                    raw[i * longs : (i + 1) * longs], "little"
                )

            # WM_HINTS: flags has InputHint, and input is False.
            hints = prop("WM_HINTS", x.XInternAtom(h, b"WM_HINTS", True))
            self.assertTrue(at(hints, 0) & 1)
            self.assertEqual(at(hints, 1), 0)
            # A map that must not take the focus, in the modern
            # spelling.
            self.assertEqual(at(prop("_NET_WM_USER_TIME", 6), 0), 0)
            # WM_NORMAL_HINTS: a min size, and no max size.
            size = prop(
                "WM_NORMAL_HINTS", x.XInternAtom(h, b"WM_SIZE_HINTS", True)
            )
            self.assertEqual(at(size, 0) & 0x30, 0x10)

    def test_the_secret_is_on_the_pipe_and_never_on_the_command_line(self):
        with contextlib.ExitStack() as stack:
            s, srv, d = self.both(stack)
            watch.on()
            self.assertTrue(self.window(d))
            line = open(f"/proc/{watch._proc.pid}/cmdline", "rb").read()
            self.assertIn(b"--screen-view", line)
            self.assertNotIn(s.cookie.hex().encode(), line)
            self.assertNotIn(s._token.encode(), line)
            env = open(f"/proc/{watch._proc.pid}/environ", "rb").read()
            self.assertNotIn(s.cookie.hex().encode(), env)
            self.assertNotIn(s._token.encode(), env)


class SixteenBitColour(_Watching):
    """The stand-in at another depth: a picture read at 24 bits and put at 16
    is a BadMatch, or noise, unless it is painted for the target."""

    DEPTH = "640x480x16"

    def test_red_arrives_as_red(self):
        with contextlib.ExitStack() as stack:
            s, srv, d = self.both(stack)
            screenrig.plain_window(s.number, s.cookie, "seen")
            self.assertTrue(
                screenrig.wait_for(
                    lambda: screenrig.by_title(s.display, "seen")
                )
            )
            watch.on()
            win = self.window(d)
            self.assertTrue(win)
            win = self.third(d, win)
            x0, y0, ww, hh = screenrig.PLAIN_PLACE
            inside = (win.x + (x0 + ww // 2) // 3, win.y + (y0 + hh // 2) // 3)
            self.assertTrue(
                screenrig.wait_for(
                    lambda: _raw_pixel(d, *inside) == (16, 0xF800), 5
                ),
                _raw_pixel(d, *inside),
            )
            depth, v = _raw_pixel(d, win.x + 2, win.y + 2)
            self.assertEqual(depth, 16)
            got = (
                (v >> 11) * 255 / 31,
                ((v >> 5) & 63) * 255 / 63,
                (v & 31) * 255 / 31,
            )
            for seen, want in zip(got, private.BACKDROP, strict=True):
                self.assertLess(abs(seen - want), 255 / 31, (v, got))


class HowItEnds(_Watching):
    def close_button(self, d, win) -> None:
        """What a window manager sends when its close button is pressed, sent
        by hand: there is none on a bare server."""
        x, h = x11._x11(), d._h()
        ev = viewer._ClientMessage()
        ev.type = 33
        ev.window = win.xid
        ev.message_type = x.XInternAtom(h, b"WM_PROTOCOLS", False)
        ev.format = 32
        ev.l[0] = x.XInternAtom(h, b"WM_DELETE_WINDOW", False)
        buf = (ctypes.c_long * 24)()
        ctypes.memmove(buf, ctypes.byref(ev), ctypes.sizeof(ev))
        x.XSendEvent.argtypes = [
            ctypes.c_void_p,
            ctypes.c_ulong,
            ctypes.c_int,
            ctypes.c_long,
            ctypes.c_void_p,
        ]
        x.XSendEvent(h, win.xid, 0, 0, ctypes.byref(buf))
        flush(x, h)

    def test_closing_the_window_is_the_person_switching_it_off(self):
        with contextlib.ExitStack() as stack:
            s, srv, d = self.both(stack)
            watch.on()
            win, p = self.window(d), watch._proc
            self.close_button(d, win)
            self.assertEqual(p.wait(5), watch.CLOSED_BY_PERSON)
            self.assertFalse(watch.wanted())
            self.assertFalse(watch.showing())
            self.assertTrue(s.alive)

    def test_it_ends_with_the_screen_and_comes_back_with_the_next(self):
        with contextlib.ExitStack() as stack:
            stack.enter_context(screenrig.force("no_namespace"))
            srv, d = self.standin(stack)
            with (
                self.started() as s,
                mock.patch.object(private, "_current", s),
            ):
                watch.on()
                self.assertTrue(self.window(d))
                p = watch._proc
            self.assertEqual(p.wait(5), viewer.SCREEN_GONE)
            self.assertTrue(watch.wanted())
            self.assertFalse(watch.showing())
            self.assertTrue(
                screenrig.wait_for(
                    lambda: not screenrig.by_title(d, viewer.TITLE)
                )
            )
            # The next screen is watched from its start, nothing
            # typed.
            with self.started() as s2:
                self.assertTrue(watch.showing())
                self.assertTrue(self.window(d))
                self.assertIsNot(watch._proc, p)

    def test_a_viewer_that_cannot_answer_is_ended_inside_the_wall(self):
        """A program that grabs the private server parks the helper in its
        capture for good; the driver ends it by its handle."""
        with contextlib.ExitStack() as stack:
            s, srv, d = self.both(stack)
            watch.on()
            self.assertTrue(self.window(d))
            p = watch._proc
            os.kill(p.pid, signal.SIGSTOP)
            t0 = time.monotonic()
            watch.off()
            self.assertLess(time.monotonic() - t0, 2 * watch.CLOSE_WALL + 1)
            self.assertIsNotNone(p.poll())

    def test_it_ends_when_this_program_does(self):
        with contextlib.ExitStack() as stack:
            s, srv, d = self.both(stack)
            watch.on()
            self.assertTrue(self.window(d))
            p = watch._proc
            # The driver going is its end of the pipe closing.
            p.stdin.close()
            self.assertEqual(p.wait(5), 0)


class WhatItRefuses(_Watching):
    def test_with_no_screen_running_it_is_armed_and_says_so(self):
        with contextlib.ExitStack() as stack:
            srv, d = self.standin(stack)
            said = watch.on()
            self.assertIn("no private screen is running", said)
            self.assertTrue(watch.wanted())
            self.assertFalse(watch.showing())

    def test_the_private_screen_itself_is_not_a_display_to_draw_on(self):
        with contextlib.ExitStack() as stack:
            s, srv, d = self.both(stack)
            with (
                mock.patch.dict(os.environ, {"DISPLAY": f":{s.number}"}),
                mock.patch.object(
                    subprocess, "Popen", side_effect=AssertionError("spawned")
                ),
            ):
                said = watch.on()
            self.assertIn("is the private screen", said)
            self.assertFalse(watch.wanted())

    def test_a_display_that_does_not_carry_the_token_is_not_read(self):
        """The helper proves the display it reads, as the driver does: handed
        the stand-in's number as the private one, it draws nothing and says
        why."""
        with contextlib.ExitStack() as stack:
            s, srv, d = self.both(stack)
            p = subprocess.Popen(
                [
                    *watch.paths.self_argv(),
                    "--screen-view",
                    json.dumps(
                        {"number": srv.number, "target": f":{srv.number}"}
                    ),
                ],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                env=watch._env(),
            )
            self.addCleanup(p.kill)
            p.stdin.write(
                json.dumps(
                    {"cookie": srv.cookie.hex(), "token": "not the token"}
                ).encode()
                + b"\n"
            )
            p.stdin.flush()
            said = json.loads(p.stdout.readline())
            self.assertIn("error", said)
            self.assertEqual(p.wait(5), viewer.CANNOT)
            self.assertFalse(screenrig.by_title(d, viewer.TITLE))

    def test_a_display_that_cannot_be_opened_is_said_and_not_wanted(self):
        with contextlib.ExitStack() as stack:
            s, srv, d = self.both(stack)
            with mock.patch.dict(os.environ, {"DISPLAY": ":4999"}):
                said = watch.on()
            self.assertIn("could not open the display :4999", said)
            self.assertFalse(watch.wanted() or watch.showing())


class TheCommand(unittest.TestCase):
    """`/screen watch`, `/screen watch on` and `/screen watch off`."""

    def setUp(self):
        from tests import test_screen_command as helpers

        self.h = helpers
        helpers.keep_agreements(self)
        self.addCleanup(watch.forget)

    def test_the_verb_is_declared_and_offered(self):
        from yvsai import commands

        cmd = commands.get("screen")
        self.assertIn("watch", list(cmd.verbs))
        (row,) = [i for i in cmd.choices(None) if i.value == "watch"]
        self.assertEqual([i.value for i in row.choices(None)], ["on", "off"])

    def test_watch_switches_it_on_and_says_what_watch_said(self):
        for arg in ("watch", "watch on"):
            with (
                self.subTest(arg),
                mock.patch.object(watch, "on", return_value="said on") as on,
            ):
                self.assertEqual(self.h.run(self.h.app(), arg), ["said on"])
                on.assert_called_once_with()

    def test_watch_off_switches_it_off(self):
        with mock.patch.object(watch, "off", return_value="said off") as off:
            self.assertEqual(
                self.h.run(self.h.app(), "watch off"), ["said off"]
            )
            off.assert_called_once_with()

    def test_anything_else_is_refused_and_switches_nothing(self):
        with (
            mock.patch.object(watch, "on", side_effect=AssertionError),
            mock.patch.object(watch, "off", side_effect=AssertionError),
        ):
            for arg in ("watch sideways", "watch on now"):
                (said,) = self.h.run(self.h.app(), arg)
                self.assertIn("/screen watch takes on or off", said)

    def test_in_the_suite_it_says_there_is_no_display(self):
        said = " ".join(self.h.run(self.h.app(), "watch"))
        self.assertIn("no display", said)
        self.assertFalse(watch.wanted())

    def test_the_view_says_so_while_watching_is_on_and_only_then(self):
        self.assertFalse(
            [ln for ln in self.h.panel("no_namespace") if "watch" in ln]
        )
        with (
            mock.patch.object(watch, "wanted", return_value=True),
            mock.patch.object(watch, "showing", return_value=False),
            mock.patch.object(watch, "persons_display", return_value=":7"),
        ):
            rows = self.h.panel("no_namespace")
        self.assertIn(
            "watch is on — a view-only window opens on :7 when one starts",
            rows,
        )
        with (
            mock.patch.object(watch, "wanted", return_value=True),
            mock.patch.object(watch, "showing", return_value=True),
            mock.patch.object(watch, "persons_display", return_value=":7"),
        ):
            rows = self.h.panel("no_namespace")
        self.assertIn("watched in a view-only window on :7", rows)

    def test_each_row_fits_a_panel_row(self):
        # Seventy cells, what a panel row holds at 80 columns.
        for showing in (True, False):
            with (
                mock.patch.object(watch, "wanted", return_value=True),
                mock.patch.object(watch, "showing", return_value=showing),
                mock.patch.object(
                    watch, "persons_display", return_value=":10.0"
                ),
            ):
                (row,) = [
                    ln
                    for ln in self.h.panel("no_namespace")
                    if "view-only" in ln
                ]
            self.assertLessEqual(len(row), 70, row)


if __name__ == "__main__":
    unittest.main()
