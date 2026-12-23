"""The view-only window can be made any size."""

from __future__ import annotations

import atexit
import contextlib
import ctypes
import json
import os
import select
import unittest
from unittest import mock

from tests import replhooks
from tests import screenrig
from tests import test_screen_watch as watching
from yvsai import paths
from yvsai.core.screen import private, viewer, watch, x11

# A machine with an X server and no libXrender draws whole fractions only: what
# is scaled here is skipped there, by name.
scaled = unittest.skipUnless(watching.RENDER, "no libXrender on this machine")
RED = bytes(screenrig.PLAIN_RGB)
BLACK = bytes(3)
# The empty part of the SCREEN, as the window shows it. The bars the window
# draws round a picture of another shape are its own, and black.
EMPTY = bytes(private.BACKDROP)
SCREEN = private.SIZE
HALF = (-(-SCREEN[0] // 2), -(-SCREEN[1] // 2))
# A stand-in display the screen fits inside nine tenths of, so the window opens
# at the screen's own size.
ROOM = (1800, 1120)
assert SCREEN[0] <= ROOM[0] * 9 // 10 and SCREEN[1] <= ROOM[1] * 9 // 10


def setUpModule():  # noqa: N802
    """The session hooks as they are at import (`tests/replhooks.py`)."""
    replhooks.pristine()


unremembered = watching.unremembered


class WhereThePictureGoes(unittest.TestCase):
    """`viewer.plan`: by how much the screen is averaged first, the image that
    leaves, and the rectangle of the window it is drawn in."""

    def test_a_window_the_screens_size_is_the_picture_itself(self):
        self.assertEqual(
            viewer.plan(1280, 800, 1280, 800, True),
            viewer.Plan(1, 1280, 800, 0, 0, 1280, 800),
        )

    def test_any_size_is_filled_and_the_shape_kept(self):
        p = viewer.plan(1280, 800, 1000, 700, True)
        self.assertEqual((p.dx, p.dy, p.dw, p.dh), (0, 37, 1000, 625))
        p = viewer.plan(1280, 800, 1000, 300, True)
        self.assertEqual((p.dx, p.dy, p.dw, p.dh), (260, 0, 480, 300))

    def test_the_server_is_never_asked_for_less_than_half(self):
        for ww in (1279, 900, 641, 640, 639, 500, 427, 320, 200, 161):
            with self.subTest(ww):
                p = viewer.plan(1280, 800, ww, 10_000, True)
                self.assertEqual(p.dw, ww)
                self.assertGreater(p.dw / p.iw, 0.5)
                self.assertLessEqual(p.dw / p.iw, 1.0)
                self.assertEqual(
                    (p.iw, p.ih), (-(-1280 // p.n), -(-800 // p.n))
                )

    def test_a_whole_fraction_needs_no_scaling_at_all(self):
        for n in (2, 3, 4):
            p = viewer.plan(1280, 800, -(-1280 // n), -(-800 // n), True)
            self.assertEqual((p.n, p.dw, p.dh), (n, p.iw, p.ih))

    def test_a_larger_window_enlarges_it(self):
        p = viewer.plan(1280, 800, 1920, 1200, True)
        self.assertEqual((p.n, p.iw, p.dw, p.dh), (1, 1280, 1920, 1200))

    def test_the_smallest_window_still_gets_a_picture(self):
        p = viewer.plan(1280, 800, 1, 1, True)
        self.assertEqual(p.n, viewer.MAX_SHRINK)
        self.assertGreaterEqual(min(p.dw, p.dh), 1)

    def test_without_the_extension_it_is_a_whole_fraction_centred(self):
        self.assertEqual(
            viewer.plan(1280, 800, 1000, 700, False),
            viewer.Plan(2, 640, 400, 180, 150, 640, 400),
        )
        # And never enlarged: the picture itself, in the middle.
        self.assertEqual(
            viewer.plan(1280, 800, 2000, 1500, False),
            viewer.Plan(1, 1280, 800, 360, 350, 1280, 800),
        )


class _Sizing(watching._Watching):
    """A stand-in display with room: the window opens at the screen's own size
    and is resized from there, as a window manager would."""

    DEPTH = f"{ROOM[0]}x{ROOM[1]}x24"

    def setUp(self):
        unremembered(self)
        super().setUp()

    def red_up(self, s):
        screenrig.plain_window(s.number, s.cookie, "seen")
        self.assertTrue(
            screenrig.wait_for(lambda: screenrig.by_title(s.display, "seen"))
        )

    def at(self, d, win, x: int, y: int) -> bytes:
        w, h, rgb = d.capture()
        i = ((win.y + y) * w + win.x + x) * 3
        return rgb[i : i + 3]

    def until(self, d, win, x, y, colour) -> None:
        self.assertTrue(
            screenrig.wait_for(lambda: self.at(d, win, x, y) == colour, 5),
            (x, y, self.at(d, win, x, y)),
        )


class AWindowOfAnySize(_Sizing):
    def test_it_opens_at_the_screens_size_and_may_be_resized(self):
        with contextlib.ExitStack() as stack:
            s, srv, d = self.both(stack)
            said = watch.on()
            self.assertIn("resize", said)
            win = self.window(d)
            self.assertEqual((win.w, win.h), SCREEN)
            x, h = x11._x11(), d._h()
            atom = x.XInternAtom(h, b"WM_NORMAL_HINTS", True)
            kind = x.XInternAtom(h, b"WM_SIZE_HINTS", True)
            raw = x11._property(x, h, win.xid, atom, kind, 32)
            longs = ctypes.sizeof(ctypes.c_long)

            def at(i):
                return int.from_bytes(
                    raw[i * longs : (i + 1) * longs], "little"
                )

            # A floor and no ceiling: PMinSize without PMaxSize.
            self.assertEqual(at(0) & 0x30, 0x10)
            self.assertLessEqual(at(5), 320)
            self.assertLessEqual(at(6), 200)
            self.assertGreater(at(5), 0)

    def test_at_half_it_is_the_whole_screen_averaged(self):
        """Exactly `shrink`, pixel for pixel: a whole fraction asks the server
        for nothing."""
        with contextlib.ExitStack() as stack:
            s, srv, d = self.both(stack)
            self.red_up(s)
            watch.on()
            win = self.resize(d, self.window(d), *HALF)
            want = self.expected(s, 2)
            self.assertTrue(
                screenrig.wait_for(lambda: self.shown(d, win) == want, 5)
            )

    @scaled
    def test_at_a_size_between_it_is_the_whole_screen_scaled(self):
        with contextlib.ExitStack() as stack:
            s, srv, d = self.both(stack)
            self.red_up(s)
            watch.on()
            f = 0.7
            win = self.resize(
                d, self.window(d), round(SCREEN[0] * f), round(SCREEN[1] * f)
            )
            x0, y0, w, h = screenrig.PLAIN_PLACE
            cx, cy = round((x0 + w / 2) * f), round((y0 + h / 2) * f)
            # The red window's edges are where 0.7 puts them, to a
            # few pixels of the filter: inside is red, outside the
            # root.
            left, right = round(x0 * f), round((x0 + w) * f)
            top, bottom = round(y0 * f), round((y0 + h) * f)
            self.until(d, win, left + 4, cy, RED)
            self.assertEqual(self.at(d, win, cx, cy), RED)
            self.assertEqual(self.at(d, win, right - 4, cy), RED)
            self.assertEqual(self.at(d, win, left - 4, cy), EMPTY)
            self.assertEqual(self.at(d, win, right + 4, cy), EMPTY)
            self.assertEqual(self.at(d, win, cx, top + 4), RED)
            self.assertEqual(self.at(d, win, cx, bottom + 4), EMPTY)

    @scaled
    def test_a_larger_window_enlarges_it(self):
        with contextlib.ExitStack() as stack:
            s, srv, d = self.both(stack)
            self.red_up(s)
            watch.on()
            f = 1.1
            win = self.resize(
                d, self.window(d), round(SCREEN[0] * f), round(SCREEN[1] * f)
            )
            x0, y0, w, h = screenrig.PLAIN_PLACE
            cx, cy = round((x0 + w / 2) * f), round((y0 + h / 2) * f)
            right = round((x0 + w) * f)
            self.until(d, win, right - 4, cy, RED)
            self.assertEqual(self.at(d, win, cx, cy), RED)
            self.assertEqual(self.at(d, win, right + 4, cy), EMPTY)
            self.assertEqual(self.at(d, win, round(x0 * f) - 4, cy), EMPTY)

    def test_a_window_of_another_shape_keeps_the_pictures_shape(self):
        with contextlib.ExitStack() as stack:
            s, srv, d = self.both(stack)
            self.red_up(s)
            watch.on()
            win = self.window(d)
            x0, y0, w, h = screenrig.PLAIN_PLACE
            self.until(d, win, x0 + w // 2, y0 + h // 2, RED)
            wide = HALF[0] + 616
            win = self.resize(d, win, wide, HALF[1])
            dx = (wide - HALF[0]) // 2
            self.until(
                d, win, dx + (x0 + w // 2) // 2, (y0 + h // 2) // 2, RED
            )
            self.assertLess(x0 + w // 2, dx)
            self.assertEqual(self.at(d, win, x0 + w // 2, y0 + h // 2), BLACK)
            self.assertEqual(self.at(d, win, 5, 200), BLACK)
            self.assertEqual(self.at(d, win, wide - 5, 200), BLACK)

    def test_a_drag_settles_on_the_last_size(self):
        with contextlib.ExitStack() as stack:
            s, srv, d = self.both(stack)
            self.red_up(s)
            watch.on()
            win = self.window(d)
            for w, h in ((1300, 800), (1100, 700), (900, 600), HALF):
                win = self.resize(d, win, w, h)
            want = self.expected(s, 2)
            self.assertTrue(
                screenrig.wait_for(lambda: self.shown(d, win) == want, 5)
            )
            self.assertTrue(watch.showing())


class OnADisplayTheScreenDoesNotFit(watching._Watching):
    """Scaled, it need not be a whole fraction."""

    DEPTH = "1920x1080x24"

    def setUp(self):
        unremembered(self)
        super().setUp()

    @scaled
    def test_the_first_window_is_as_large_as_fits_and_says_so(self):
        with contextlib.ExitStack() as stack:
            s, srv, d = self.both(stack)
            said = watch.on()
            win = self.window(d)
            # 972 high, and the screen's shape: 1555 wide.
            self.assertEqual((win.w, win.h), (1555, 972))
            self.assertIn("fitted to your display", said)
            self.assertNotIn("a half", said)

    def test_where_the_server_cannot_scale_it_is_a_whole_fraction(self):
        self.assertEqual(viewer.fit(*SCREEN, 1920, 1080), 2)
        win = None
        with contextlib.ExitStack() as stack:
            srv, d = self.standin(stack)
            win = viewer._Window(os.environ["DISPLAY"], *SCREEN, smooth=False)
            stack.callback(win.close)
            self.assertEqual((win.ww, win.wh, win.n), (*HALF, 2))
            self.assertFalse(win.fitted)


class TheSizeOutlivesTheProcess(_Sizing):
    """The size is read off the pipe whenever the switch is asked something,
    and with a window that opens by itself nobody asks: a user drags it out,
    works, and quits."""

    def test_a_size_nobody_asked_about_is_kept_when_the_process_ends(self):
        with contextlib.ExitStack() as stack:
            s, srv, d = self.both(stack)
            watch.on()
            p = watch._proc
            self.resize(d, self.window(d), 800, 500)
            # Nothing is asked of the switch from here. The
            # viewer's line is waited for on its pipe and not read.
            self.assertTrue(select.select([p.stdout.fileno()], [], [], 5)[0])
            self.assertFalse(paths.screen_view_file().exists())
            # What the interpreter runs as it ends.
            watch._at_exit()
            self.assertEqual(
                json.loads(paths.screen_view_file().read_text()),
                {"size": [800, 500]},
            )

    def test_the_first_window_asks_to_be_heard_at_the_end_and_only_it(self):
        self.addCleanup(setattr, watch, "_registered", watch._registered)
        watch._registered = False
        with contextlib.ExitStack() as stack:
            reg = stack.enter_context(mock.patch.object(atexit, "register"))
            s, srv, d = self.both(stack)
            watch.on()
            self.assertTrue(self.window(d))
            watch.off()
            self.assertTrue(
                screenrig.wait_for(
                    lambda: not screenrig.by_title(d, viewer.TITLE)
                )
            )
            watch.on()
            self.assertTrue(self.window(d))
            reg.assert_called_once_with(watch._at_exit)

    def test_with_no_window_the_end_does_nothing_and_never_raises(self):
        self.assertIsNone(watch._proc)
        watch._at_exit()
        with mock.patch.object(watch, "_heard", side_effect=OSError("gone")):
            with contextlib.ExitStack() as stack:
                s, srv, d = self.both(stack)
                watch.on()
                self.assertTrue(self.window(d))
                watch._at_exit()


class ASizeItHadBefore(_Sizing):
    def test_back_at_a_size_it_had_the_picture_is_still_right(self):
        """The image a size is drawn through is kept, and so must be the layout
        that image reported: its rows are as long as it is wide, and a row laid
        out for another width is noise."""
        with contextlib.ExitStack() as stack:
            s, srv, d = self.both(stack)
            self.red_up(s)
            watch.on()
            win = self.window(d)
            full = self.expected(s)
            self.assertTrue(
                screenrig.wait_for(lambda: self.shown(d, win) == full, 5)
            )
            win = self.resize(d, win, *HALF)
            half = self.expected(s, 2)
            self.assertTrue(
                screenrig.wait_for(lambda: self.shown(d, win) == half, 5)
            )
            win = self.resize(d, win, *SCREEN)
            self.assertTrue(
                screenrig.wait_for(lambda: self.shown(d, win) == full, 5)
            )
            win = self.resize(d, win, *HALF)
            self.assertTrue(
                screenrig.wait_for(lambda: self.shown(d, win) == half, 5)
            )
            self.assertTrue(watch.showing())


class ADisplayWhoseServerCannotScale(_Sizing):
    """A real server started without RENDER, and the real viewer process on it:
    asked, the server says no, and the window is what `WithoutTheExtension`
    drives in this process."""

    FLAGS = ("-extension", "RENDER")

    def test_the_window_opens_resizes_and_shows_a_whole_fraction(self):
        with contextlib.ExitStack() as stack:
            s, srv, d = self.both(stack)
            self.red_up(s)
            watch.on()
            win = self.window(d)
            self.assertEqual((win.w, win.h), SCREEN)
            win = self.resize(d, win, 1000, 700)
            x0, y0, w, h = screenrig.PLAIN_PLACE
            # Half size in the middle, pixel for pixel.
            dx, dy = (1000 - HALF[0]) // 2, (700 - HALF[1]) // 2
            self.until(
                d, win, dx + (x0 + w // 2) // 2, dy + (y0 + h // 2) // 2, RED
            )
            want = self.expected(s, 2)
            W, H, got = d.capture()
            self.assertEqual(
                x11.crop(W, H, got, (win.x + dx, win.y + dy, *HALF)),
                want,
            )
            self.assertEqual(self.at(d, win, dx - 10, 300), BLACK)
            self.assertEqual(self.at(d, win, 5, 5), BLACK)
            self.assertTrue(watch.showing())


class NewsNobodyReads(unittest.TestCase):
    """`viewer._tell`: the size is told on a pipe the driver reads when it next
    looks, which may be never."""

    def pipe(self):
        r, w = os.pipe()
        self.addCleanup(os.close, r)
        self.addCleanup(os.close, w)
        os.set_blocking(w, False)
        return r, w

    def test_a_line_is_written_whole_and_said_to_be(self):
        r, w = self.pipe()
        self.assertIs(viewer._tell({"size": [800, 500]}, w), True)
        self.assertEqual(os.read(r, 4096), b'{"size": [800, 500]}\n')

    def test_a_full_pipe_drops_it_says_so_and_never_waits(self):
        r, w = self.pipe()
        try:
            while True:
                os.write(w, b"x" * 4096)
        except BlockingIOError:
            pass
        self.assertIs(viewer._tell({"size": [800, 500]}, w), False)
        os.set_blocking(r, False)
        try:
            while os.read(r, 65536):
                pass
        except BlockingIOError:
            pass
        self.assertIs(viewer._tell({"size": [800, 500]}, w), True)

    def test_a_pipe_that_has_gone_is_not_an_error(self):
        r, w = os.pipe()
        os.close(r)
        self.addCleanup(os.close, w)
        self.assertIs(viewer._tell({"size": [1, 1]}, w), False)

    def test_the_loop_tells_a_size_again_until_it_is_taken(self):
        """Read off the source: `told` moves only where `_tell` said the line
        was written, so a size dropped at a full pipe is told again on the next
        frame and the LAST size is what is kept."""
        import inspect

        src = inspect.getsource(viewer.view_main)
        self.assertIn('if _tell({"size": list(now)}):', src)
        self.assertRegex(
            src, r"if _tell\(\{\"size\": list\(now\)\}\):\s+told = now"
        )


@scaled
class SixteenBitsAtAnySize(_Sizing):
    DEPTH = f"{ROOM[0]}x{ROOM[1]}x16"

    def test_red_is_still_red_when_scaled(self):
        with contextlib.ExitStack() as stack:
            s, srv, d = self.both(stack)
            self.red_up(s)
            watch.on()
            win = self.resize(d, self.window(d), 896, 560)
            x0, y0, w, h = screenrig.PLAIN_PLACE
            at = (
                win.x + round((x0 + w / 2) * 0.7),
                win.y + round((y0 + h / 2) * 0.7),
            )
            self.assertTrue(
                screenrig.wait_for(
                    lambda: watching._raw_pixel(d, *at) == (16, 0xF800), 5
                ),
                watching._raw_pixel(d, *at),
            )


class WithoutTheExtension(_Sizing):
    """The window itself, in this process, told not to use RENDER: what a
    display without it gets."""

    def picture(self) -> bytes:
        # Left half red, right half blue.
        w, h = SCREEN
        row = RED * (w // 2) + b"\x00\x00\xff" * (w - w // 2)
        return row * h

    def drawn(self, stack, d, smooth: bool):
        win = viewer._Window(os.environ["DISPLAY"], *SCREEN, smooth=smooth)
        # Closed before its server goes, never after
        stack.callback(win.close)
        self.assertIs(win.smooth, smooth)
        win.show(*SCREEN, self.picture())
        on = self.resize(d, self.window(d), 1000, 700)
        self.assertTrue(
            screenrig.wait_for(lambda: win.events() == "resized", 5)
        )
        win.show(*SCREEN, self.picture())
        return on

    def test_it_snaps_to_a_whole_fraction_in_the_middle(self):
        with contextlib.ExitStack() as stack:
            srv, d = self.standin(stack)
            on = self.drawn(stack, d, smooth=False)
            # Half size in the middle of 1000×700, and the window's
            # own black round it.
            dx, dy = (1000 - HALF[0]) // 2, (700 - HALF[1]) // 2
            self.until(d, on, dx + 10, dy + 10, RED)
            self.assertEqual(
                self.at(d, on, dx + HALF[0] - 10, dy + 10), b"\x00\x00\xff"
            )
            self.assertEqual(self.at(d, on, dx - 10, dy + 10), BLACK)
            self.assertEqual(self.at(d, on, 500, dy - 10), BLACK)
            self.assertEqual(self.at(d, on, 500, dy + HALF[1] + 5), BLACK)

    @scaled
    def test_with_it_the_same_window_is_filled(self):
        with contextlib.ExitStack() as stack:
            srv, d = self.standin(stack)
            on = self.drawn(stack, d, smooth=True)
            # 1000×625 at (0, 37): the left edge is picture, not
            # bar.
            self.until(d, on, 5, 300, RED)
            self.assertEqual(self.at(d, on, 995, 300), b"\x00\x00\xff")
            self.assertEqual(self.at(d, on, 500, 10), BLACK)


class TheSizeIsRemembered(_Sizing):
    def test_the_next_window_opens_at_the_size_the_last_was_left_at(self):
        with contextlib.ExitStack() as stack:
            s, srv, d = self.both(stack)
            watch.on()
            self.resize(d, self.window(d), 800, 500)
            self.assertTrue(
                screenrig.wait_for(
                    lambda: (watch.showing(), watch.size())[1] == (800, 500),
                    5,
                )
            )
            watch.off()
            self.assertEqual(
                json.loads(paths.screen_view_file().read_text()),
                {"size": [800, 500]},
            )
            self.assertTrue(
                screenrig.wait_for(
                    lambda: not screenrig.by_title(d, viewer.TITLE)
                )
            )
            said = watch.on()
            win = self.window(d)
            self.assertEqual((win.w, win.h), (800, 500))
            self.assertIn("800×500", said)

    def test_closing_it_with_the_button_keeps_the_size_too(self):
        with contextlib.ExitStack() as stack:
            s, srv, d = self.both(stack)
            watch.on()
            win, p = self.resize(d, self.window(d), 900, 300), watch._proc
            self.assertTrue(
                screenrig.wait_for(
                    lambda: (watch.showing(), watch.size())[1] == (900, 300),
                    5,
                )
            )
            watching.HowItEnds.close_button(self, d, win)
            p.wait(5)
            self.assertFalse(watch.showing())
            self.assertEqual(watch.size(), (900, 300))

    def test_another_process_reads_it_off_the_file(self):
        paths.screen_view_file().write_text('{"size": [700, 450]}')
        watch._size = watch._UNREAD
        with contextlib.ExitStack() as stack:
            s, srv, d = self.both(stack)
            watch.on()
            win = self.window(d)
            self.assertEqual((win.w, win.h), (700, 450))

    def test_a_size_larger_than_the_display_is_cut_to_it(self):
        paths.screen_view_file().write_text('{"size": [5000, 4000]}')
        watch._size = watch._UNREAD
        with contextlib.ExitStack() as stack:
            s, srv, d = self.both(stack)
            watch.on()
            win = self.window(d)
            self.assertLessEqual(win.w, ROOM[0])
            self.assertLessEqual(win.h, ROOM[1])
            self.assertGreaterEqual(win.w, SCREEN[0])

    def test_a_file_that_holds_no_size_is_not_one(self):
        for junk in (
            "not json",
            "[1, 2, 3]",
            '{"size": ["a", 3]}',
            '{"size": [0, -5]}',
            '{"size": [800]}',
            '{"size": [true, 500]}',
            '{"size": [1e9, 1e9]}',
        ):
            with self.subTest(junk):
                paths.screen_view_file().write_text(junk)
                watch._size = watch._UNREAD
                self.assertIsNone(watch.size())

    def test_the_file_is_in_the_home_and_named_once(self):
        f = paths.screen_view_file()
        self.assertEqual(f.parent, paths.home())
        self.assertEqual(f.name, "screen-view.json")

    def test_a_home_that_cannot_be_written_costs_only_the_memory(self):
        with contextlib.ExitStack() as stack:
            s, srv, d = self.both(stack)
            watch.on()
            self.resize(d, self.window(d), 800, 500)
            with mock.patch.object(
                paths, "screen_view_file", side_effect=OSError("read-only")
            ):
                self.assertTrue(
                    screenrig.wait_for(
                        lambda: (
                            (watch.showing(), watch.size())[1] == (800, 500)
                        ),
                        5,
                    )
                )
                self.assertEqual(watch.off(), "stopped watching")


if __name__ == "__main__":
    unittest.main()
