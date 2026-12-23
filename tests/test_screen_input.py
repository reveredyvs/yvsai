"""Input on a private screen: clicks, keys and text, through XTEST."""

from __future__ import annotations

import ctypes
import os
import subprocess
import sys
import threading
import time
import unittest
from contextlib import ExitStack
from unittest import mock
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from tests import replhooks
from tests import screenrig  # noqa: E402
from tests.screenrig import (  # noqa: E402
    by_title,
    processes_naming,
    sweep,
    wait_for,
    wait_for_text,
)
from yvsai import paths  # noqa: E402
from yvsai.core.screen import private, x11  # noqa: E402

# A toolkit dialog on a fenced screen takes a second or two to map, more on a
# loaded machine; these are walls, not waits.
MAP_WALL = 20
TEXT_WALL = 10


def entry_centre(w: x11.Window) -> tuple[int, int]:
    """The middle of a zenity entry's text field."""
    return w.x + w.w // 2, w.y + w.h * 4 // 7


def scale_track(w: x11.Window) -> tuple[int, int]:
    return w.x + w.w // 2, w.y + w.h * 4 // 7


def drawn(d: x11.Display, w: x11.Window) -> bool:
    """Whether the window has drawn its first frame: more than a few colours in
    its rectangle, sampled every third pixel."""
    sw, sh, rgb = d.capture()
    seen = set()
    for y in range(max(0, w.y), min(sh, w.y + w.h), 3):
        for x in range(max(0, w.x), min(sw, w.x + w.w), 3):
            i = (y * sw + x) * 3
            seen.add(rgb[i : i + 3])
            if len(seen) > 4:
                return True
    return False


def ok_button(w: x11.Window) -> tuple[int, int]:
    """The middle of a zenity entry's OK button: the right half of the bottom
    row, whose middle sits 25 rows above the window's foot."""
    return w.x + w.w * 3 // 4, w.y + w.h - 25


def nobody_on(home: str) -> list[int]:
    """The pids of this user's processes whose environment gives `home` as
    HOME."""
    needle = f"HOME={home}".encode()
    out = []
    for name in os.listdir("/proc"):
        if not name.isdigit():
            continue
        try:
            with open(f"/proc/{name}/environ", "rb") as f:
                env = f.read().split(b"\0")
        except OSError:
            continue
        if needle in env:
            out.append(int(name))
    return out


class _Screen(unittest.TestCase):
    """A started screen per test, stopped whatever happened, with nothing of it
    left running afterwards."""

    def setUp(self):
        screenrig.need("Xvfb", "dbus-daemon", "zenity")
        stack = ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(screenrig.force(screenrig.buildable()[0]))
        run, self.home = (
            paths.screen_run_dir(),
            str(paths.screen_dir() / "home"),
        )
        stack.callback(sweep, run)
        s = private.Private()
        stack.callback(self._left_nothing, run)
        stack.callback(s.stop)
        s.start()
        self.s, self.d = s, s.display

    def _left_nothing(self, run) -> None:
        # Checked before the sweep, so a leak fails the test rather
        # than being quietly killed by it.
        self.assertEqual(wait_for(lambda: not processes_naming(run)), True)
        self.assertEqual(wait_for(lambda: not nobody_on(self.home)), True)

    def entry(self, title: str, *kind: str) -> tuple[int, x11.Window]:
        """Start a zenity dialog titled `title`."""
        pid = self.s.spawn(
            ["zenity", *(kind or ("--entry",)), f"--title={title}"]
            + ["--text=type here"],
            cwd=self.home,
        )
        w = wait_for(lambda: by_title(self.d, title), MAP_WALL)
        self.assertIsNotNone(w, f"{title} never mapped")
        return pid, w

    def answer(self, pid: int) -> str:
        return wait_for_text(self.s.log(pid), TEXT_WALL).strip()

    def keymap(self) -> str:
        """The server's keyboard map as `xmodmap -pke` prints it."""
        screenrig.need("xmodmap")
        env = screenrig.child_env()
        env["DISPLAY"] = f":{self.s.number}"
        env["XAUTHORITY"] = str(paths.screen_run_dir() / "xauth")
        return subprocess.run(
            ["xmodmap", "-pke"],
            env=env,
            capture_output=True,
            text=True,
            check=True,
            timeout=10,
        ).stdout


class OneWindow(_Screen):
    def test_typed_ascii_lands_in_the_focused_field(self):
        pid, w = self.entry("one")
        self.d.click(*entry_centre(w))
        self.d.type_text("hello World-1")
        self.d.key("Return")
        self.assertEqual(self.answer(pid), "hello World-1")

    def test_text_that_is_not_ascii_lands_as_written(self):
        pid, w = self.entry("one")
        self.d.click(*entry_centre(w))
        self.d.type_text("é執事 ß")
        self.d.key("Return")
        self.assertEqual(self.answer(pid), "é執事 ß")

    def test_more_characters_than_free_keys_still_land(self):
        # The default map has nineteen keycodes with nothing on them,
        # and this has twenty-nine distinct characters it lacks
        text = "é執事 ß" + "".join(chr(c) for c in range(0x4E00, 0x4E19))
        pid, w = self.entry("one")
        self.d.click(*entry_centre(w))
        with mock.patch.object(
            x11.Display, "_bind", autospec=True, side_effect=x11.Display._bind
        ) as bind:
            self.d.type_text(text)
        self.d.key("Return")
        self.assertEqual(self.answer(pid), text)
        self.assertEqual(self.d._spare, [])
        self.assertEqual(bind.call_count, 29)
        self.assertGreater(bind.call_count, len(self.d._lent))

    def test_a_repeated_unmapped_character_does_not_rebind(self):
        pid, w = self.entry("one")
        self.d.click(*entry_centre(w))
        with mock.patch.object(
            x11.Display, "_bind", autospec=True, side_effect=x11.Display._bind
        ) as bind:
            self.d.type_text("é")
            self.d.type_text("éé")
            self.d.key("Return")
        self.assertEqual(self.answer(pid), "ééé")
        self.assertEqual(bind.call_count, 1)

    def test_the_keyboard_map_is_given_back_at_close(self):
        _pid, w = self.entry("one")
        before = self.keymap()
        self.d.click(*entry_centre(w))
        self.d.type_text("é執事 ß")
        self.assertNotIn("eacute", before)
        self.assertIn("eacute", self.keymap())
        self.d.close()
        self.assertEqual(self.keymap(), before)

    def test_a_display_that_borrowed_nothing_changes_nothing(self):
        _pid, w = self.entry("one")
        before = self.keymap()
        self.d.click(*entry_centre(w))
        self.d.type_text("Plain ASCII, shifted too: ~!")
        self.assertEqual(self.keymap(), before)
        self.d.close()
        self.assertEqual(self.keymap(), before)

    def test_a_combination_is_pressed_and_released(self):
        pid, w = self.entry("one")
        self.d.click(*entry_centre(w))
        self.d.type_text("abc")
        self.d.key("ctrl+a")
        # Released, or the next letters would be ctrl+x, ctrl+y,
        # ctrl+z.
        self.d.type_text("xyz")
        self.d.key("Return")
        self.assertEqual(self.answer(pid), "xyz")

    def test_a_point_off_the_screen_is_refused(self):
        w, h = self.d.size()
        for x, y in ((w, 10), (10, h), (-1, 10), (10, -1)):
            with self.subTest((x, y)):
                with self.assertRaises(ValueError):
                    self.d.click(x, y)
                with self.assertRaises(ValueError):
                    self.d.move(x, y)
                with self.assertRaises(ValueError):
                    self.d.scroll(x, y, 3)
        # The control, where an off-by-one would live: the last pixel
        # is on the screen.
        self.d.move(w - 1, h - 1)
        self.d.click(0, 0)

    def test_a_scroll_goes_the_way_its_sign_says(self):
        pid, w = self.entry("down", "--scale", "--value=50")
        self.assertTrue(wait_for(lambda: drawn(self.d, w), MAP_WALL))
        self.d.scroll(*scale_track(w), 3)
        self.d.key("Return")
        self.assertLess(int(self.answer(pid)), 50)
        pid, w = self.entry("up", "--scale", "--value=50")
        self.assertTrue(wait_for(lambda: drawn(self.d, w), MAP_WALL))
        self.d.scroll(*scale_track(w), -3)
        self.d.key("Return")
        self.assertGreater(int(self.answer(pid)), 50)

    def test_arguments_that_are_not_an_act_are_refused(self):
        refused = [
            lambda: self.d.click(10, 10, button=0),
            lambda: self.d.click(10, 10, button=10),
            lambda: self.d.click(10, 10, count=0),
            lambda: self.d.scroll(10, 10, 1.5),
            lambda: self.d.scroll(10, 10, True),
            lambda: self.d.raise_window(0),
            lambda: self.d.raise_window(-1),
            lambda: self.d.raise_window(True),
            lambda: self.d.focus(0),
            lambda: self.d.focus(-1),
            lambda: self.d.focus(True),
        ]
        for i, act in enumerate(refused):
            with self.subTest(i), self.assertRaises(ValueError):
                act()
        with self.assertRaises(x11.BadKey):
            self.d.key(42)

    def test_a_control_character_refuses_the_whole_text(self):
        pid, w = self.entry("one")
        self.d.click(*entry_centre(w))
        with self.assertRaisesRegex(ValueError, "control character"):
            self.d.type_text("before\x07after")
        self.d.key("Return")
        self.assertEqual(self.answer(pid), "")
        self.assertEqual(
            [code for _, code, _ in wait_for(self.s.exited, TEXT_WALL)], [0]
        )

    def test_no_key_left_to_lend_refuses_the_text(self):
        pid, w = self.entry("one")
        self.d.click(*entry_centre(w))
        # A map with no free keycode and nothing lent yet.
        self.d._spare = []
        with self.assertRaisesRegex(RuntimeError, "no free key"):
            self.d.type_text("abé")
        self.d.key("Return")
        self.assertEqual(self.answer(pid), "")
        self.assertEqual(
            [code for _, code, _ in wait_for(self.s.exited, TEXT_WALL)], [0]
        )

    def test_the_four_modifiers_are_real_modifiers_here(self):
        pid, w = self.entry("one")
        self.d.click(*entry_centre(w))
        with mock.patch.object(
            x11.Display, "_lend", autospec=True, side_effect=AssertionError
        ) as lend:
            self.d.type_text("abc")
            for name in ("super", "alt", "shift", "ctrl"):
                self.d.key(f"{name}+End")
            self.d.key("ctrl+a")
            self.d.type_text("ok")
            self.d.key("Return")
        lend.assert_not_called()
        self.assertEqual(self.answer(pid), "ok")

    def test_a_modifier_the_keyboard_lacks_is_never_lent_a_key(self):
        pid, w = self.entry("one")
        self.d.click(*entry_centre(w))
        with (
            mock.patch.object(
                x11.Display, "_modifier_codes", return_value=frozenset()
            ),
            mock.patch.object(
                x11.Display, "_lend", autospec=True, side_effect=AssertionError
            ) as lend,
        ):
            with self.assertRaisesRegex(x11.BadKey, "no 'ctrl' modifier"):
                self.d.key("ctrl+a")
            with self.assertRaisesRegex(x11.BadKey, "'a'"):
                self.d.key("a+b")
        lend.assert_not_called()
        self.d.key("Return")
        self.assertEqual(self.answer(pid), "")

    def test_a_modifier_is_pressed_on_the_code_the_modifier_map_holds(self):
        # A map Xvfb does not have, put together here: Super_L on two
        # codes, and only the higher one a modifier.
        lo, per, rows = self.d._keymap()
        super_l = x11._x11().XStringToKeysym(b"Super_L")
        low, high = 133, 206
        rows = list(rows)
        rows[low - lo] = (super_l,) + (0,) * (per - 1)
        rows[high - lo] = (super_l,) + (0,) * (per - 1)
        pressed = []
        with (
            mock.patch.object(
                x11.Display, "_keymap", return_value=(lo, per, rows)
            ),
            mock.patch.object(
                x11.Display, "_modifier_codes", return_value=frozenset({high})
            ),
            mock.patch.object(
                x11.Display,
                "_press",
                autospec=True,
                side_effect=lambda _self, held, code: pressed.append(held),
            ),
        ):
            self.d.key("super+x")
        self.assertEqual(pressed, [[high]])

    def test_an_unknown_key_is_named(self):
        pid, w = self.entry("one")
        with self.assertRaisesRegex(x11.BadKey, "Retrun"):
            self.d.key("Retrun")
        with self.assertRaisesRegex(x11.BadKey, "Retrun"):
            self.d.key("ctrl+Retrun")
        self.d.click(*entry_centre(w))
        self.d.type_text("a")
        self.d.key("Return")
        self.assertEqual(self.answer(pid), "a")


class TheSmallerRules(_Screen):
    def test_no_xtest_changes_nothing(self):
        _pid, w = self.entry("one")
        before = self.keymap()

        def missing():
            raise x11.Missing("libXtst.so.6 is not installed")

        with mock.patch.object(x11, "_xtst", side_effect=missing):
            for act in (
                lambda: self.d.type_text("é"),
                lambda: self.d.key("Return"),
                lambda: self.d.click(*entry_centre(w)),
                lambda: self.d.move(1, 1),
                lambda: self.d.scroll(1, 1, 1),
            ):
                with self.assertRaises(x11.Missing):
                    act()
        self.assertEqual(self.d._held, {})
        self.assertEqual(self.keymap(), before)

    def test_caps_lock_refuses_text_until_it_is_off(self):
        pid, w = self.entry("one")
        self.d.click(*entry_centre(w))
        self.d.key("Caps_Lock")
        with self.assertRaisesRegex(ValueError, "Caps_Lock"):
            self.d.type_text("hello")
        self.d.key("Caps_Lock")
        self.d.type_text("hello")
        self.d.key("Return")
        self.assertEqual(self.answer(pid), "hello")

    def test_an_empty_key_name_says_how_to_spell_plus(self):
        for combo in ("ctrl+", "+", "ctrl++"):
            with self.subTest(combo):
                with self.assertRaisesRegex(x11.BadKey, "'plus'"):
                    self.d.key(combo)

    def test_a_carriage_return_is_return(self):
        for title, text, landed in (
            ("crlf", "ab\r\n", "ab"),
            ("cr", "cd\r", "cd"),
        ):
            with self.subTest(title):
                pid, w = self.entry(title)
                self.d.focus(w.xid)
                self.d.type_text(text)
                self.assertEqual(self.answer(pid), landed)

    def test_a_close_whose_restore_fails_still_disconnects(self):
        _pid, w = self.entry("one")
        self.d.click(*entry_centre(w))
        self.d.type_text("é")
        with (
            mock.patch.object(
                x11.Display, "_bind", side_effect=RuntimeError("restore")
            ),
            mock.patch.object(x11, "_close", wraps=x11._close) as close,
        ):
            with self.assertRaisesRegex(RuntimeError, "restore"):
                self.d.close()
        close.assert_called_once()
        self.assertIsNone(self.d._handle)


class TheLibrariesAreDeclaredBeforeUse(unittest.TestCase):
    def test_a_second_caller_waits_for_the_declarations(self):
        for name, loader, fn in (
            ("libXtst.so.6", x11._xtst, "XTestFakeKeyEvent"),
            ("libX11.so.6", x11._x11, "XRaiseWindow"),
        ):
            with self.subTest(name):
                self._race(name, loader, fn)

    def _race(self, name, loader, fn):
        real, stored = x11._lib, threading.Event()

        def slow_lib(n):
            lib = real(n)
            if n == name and not stored.is_set():
                # The first caller only: stored, and not yet
                # declared.
                stored.set()
                time.sleep(0.3)
            return lib

        with (
            mock.patch.dict(x11._libs, clear=True),
            mock.patch.object(x11, "_lib", side_effect=slow_lib),
        ):
            # A fresh instance, so its functions carry no types
            # yet.
            x11._libs.pop(name, None)
            first = threading.Thread(target=loader, daemon=True)
            first.start()
            self.assertTrue(stored.wait(5))
            # Read the moment the second call returns: after the
            # first thread finishes, the same instance is declared
            # either way.
            types = getattr(loader(), fn).argtypes
            first.join(5)
            self.assertIsNotNone(types)


class AWindowSaysWhoDrewIt(_Screen):
    def test_a_pid_of_the_wrong_type_or_length_is_none(self):
        p = screenrig.plain_window(self.s.number, self.s.cookie, "claims")
        self.addCleanup(screenrig.stop, p)
        w = wait_for(lambda: by_title(self.d, "claims"), MAP_WALL)
        self.assertIsNotNone(w)
        x, h = x11._x11(), self.d._handle
        pid_atom = x.XInternAtom(h, b"_NET_WM_PID", 0)

        def claim(kind: bytes, fmt: int, data: bytes, n: int):
            x.XChangeProperty(
                h, w.xid, pid_atom, x.XInternAtom(h, kind, 0), fmt, 0, data, n
            )
            x.XSync(h, 0)
            return by_title(self.d, "claims").pid

        one = bytes(ctypes.c_long(4242))
        self.assertIsNone(claim(b"STRING", 8, b"4242", 4))
        self.assertIsNone(claim(b"CARDINAL", 32, one * 2, 2))
        self.assertIsNone(claim(b"CARDINAL", 8, b"\x01", 1))
        # The control: the same window with one CARDINAL names its pid.
        self.assertEqual(claim(b"CARDINAL", 32, one, 1), 4242)

    def test_a_toolkit_window_names_its_process(self):
        pid, w = self.entry("one")
        self.assertEqual(w.pid, pid)

    def test_a_bare_window_names_none(self):
        p = screenrig.plain_window(self.s.number, self.s.cookie, "bare")
        self.addCleanup(screenrig.stop, p)
        w = wait_for(lambda: by_title(self.d, "bare"), MAP_WALL)
        self.assertIsNotNone(w)
        self.assertIsNone(w.pid)

    def test_only_one_positive_32_bit_number_is_a_pid(self):
        def longs(*vs):
            return b"".join(ctypes.c_long(v) for v in vs)

        self.assertEqual(x11._wm_pid(longs(4242)), 4242)
        for raw in (
            None,
            b"",
            longs(0),
            longs(-5),
            longs(1 << 32),
            longs(1, 2),
            b"\x01",
        ):
            with self.subTest(raw):
                self.assertIsNone(x11._wm_pid(raw))


class EveryActIsBounded(_Screen):
    def test_a_click_is_at_most_three_presses(self):
        pid, w = self.entry("one")
        self.d.click(*entry_centre(w), count=x11.MAX_CLICKS)
        with self.assertRaisesRegex(ValueError, str(x11.MAX_CLICKS)):
            self.d.click(*entry_centre(w), count=x11.MAX_CLICKS + 1)
        self.d.type_text("a")
        self.d.key("Return")
        self.assertEqual(self.answer(pid), "a")

    def test_a_scroll_is_at_most_fifty_notches_and_never_none(self):
        # A scale from 0 to 200 starting at 50.
        pid, w = self.entry(
            "s", "--scale", "--value=50", "--min-value=0", "--max-value=200"
        )
        with self.assertRaisesRegex(ValueError, str(x11.MAX_SCROLL)):
            self.d.scroll(*scale_track(w), x11.MAX_SCROLL + 1)
        with self.assertRaisesRegex(ValueError, str(x11.MAX_SCROLL)):
            self.d.scroll(*scale_track(w), -x11.MAX_SCROLL - 1)
        with self.assertRaises(ValueError):
            self.d.scroll(*scale_track(w), 0)
        self.d.scroll(*scale_track(w), -x11.MAX_SCROLL)
        self.d.key("Return")
        self.assertEqual(self.answer(pid), "100")

    def test_a_text_is_at_most_five_hundred_characters(self):
        pid, w = self.entry("one")
        self.d.click(*entry_centre(w))
        with self.assertRaisesRegex(ValueError, str(x11.MAX_TEXT)):
            self.d.type_text("b" * (x11.MAX_TEXT + 1))
        text = ("abcdefghij" * 50)[: x11.MAX_TEXT]
        self.d.type_text(text)
        self.d.key("Return")
        # The refused text typed none of itself.
        self.assertEqual(self.answer(pid), text)


class ACloseDoesNotWaitBehindAnAct(_Screen):
    def test_close_from_another_thread_stops_a_long_text_at_once(self):
        # A hundred and twenty characters the map lacks, on nineteen
        # free keys: a hundred rebinds, twenty seconds of settles if
        # nothing stops it.
        text = "".join(chr(c) for c in range(0x4E00, 0x4E00 + 120))
        _pid, w = self.entry("one")
        self.d.click(*entry_centre(w))
        raised = []

        def typing():
            try:
                self.d.type_text(text)
            except BaseException as e:  # noqa: BLE001
                raised.append(e)

        t = threading.Thread(target=typing, daemon=True)
        t.start()
        # Past the free keys, so the act is in its rebinding stretch.
        self.assertTrue(
            wait_for(lambda: self.d._spare == [] and len(self.d._lent) > 0)
        )
        start = time.monotonic()
        self.d.close()
        took = time.monotonic() - start
        t.join(TEXT_WALL)
        self.assertFalse(t.is_alive())
        self.assertLess(took, 1.0)
        self.assertEqual([type(e) for e in raised], [x11.Gone])


class ACloseNeverFreesAHandleInUse(_Screen):
    def test_a_capture_inside_xlib_holds_the_close_off_until_the_wall(self):
        x = x11._x11()
        real_get, entered, release = (
            x.XGetImage,
            threading.Event(),
            (threading.Event()),
        )

        def held_get(*args):
            entered.set()
            release.wait(10)
            return real_get(*args)

        out = []
        with (
            mock.patch.object(x, "XGetImage", side_effect=held_get),
            mock.patch.object(
                x, "XCloseDisplay", wraps=x.XCloseDisplay
            ) as closed,
            mock.patch.object(x11, "CLOSE_WALL", 0.5),
        ):
            t = threading.Thread(
                target=lambda: out.append(self.d.capture()), daemon=True
            )
            t.start()
            self.assertTrue(entered.wait(5))
            start = time.monotonic()
            # Abandoned, by design: the test process keeps this
            # connection until the rig's server stops. Do not close
            # it to tidy up.
            self.d.close()
            took = time.monotonic() - start
            # Back at the wall, and nothing freed under the call.
            self.assertGreaterEqual(took, 0.5)
            self.assertLess(took, 2.0)
            closed.assert_not_called()
            release.set()
            t.join(5)
            self.assertFalse(t.is_alive())
            self.assertEqual(len(out), 1)
            self.assertEqual(out[0][:2], private.SIZE)
            closed.assert_not_called()

    def test_an_act_inside_xlib_holds_the_close_off_until_the_wall(self):
        t11, entered, release = (
            x11._xtst(),
            threading.Event(),
            (threading.Event()),
        )
        real_motion = t11.XTestFakeMotionEvent

        def held_motion(*args):
            entered.set()
            release.wait(10)
            return real_motion(*args)

        x = x11._x11()
        raised = []

        def moving():
            try:
                self.d.move(10, 10)
            except BaseException as e:  # noqa: BLE001
                raised.append(e)

        with (
            mock.patch.object(
                t11, "XTestFakeMotionEvent", side_effect=held_motion
            ),
            mock.patch.object(
                x, "XCloseDisplay", wraps=x.XCloseDisplay
            ) as closed,
            mock.patch.object(x11, "CLOSE_WALL", 0.5),
        ):
            t = threading.Thread(target=moving, daemon=True)
            t.start()
            self.assertTrue(entered.wait(5))
            start = time.monotonic()
            # Abandoned, by design: the test process keeps this
            # connection until the rig's server stops. Do not close
            # it to tidy up.
            self.d.close()
            took = time.monotonic() - start
            self.assertGreaterEqual(took, 0.5)
            self.assertLess(took, 2.0)
            closed.assert_not_called()
            release.set()
            t.join(5)
            self.assertFalse(t.is_alive())
            self.assertEqual([type(e) for e in raised], [x11.Gone])
            closed.assert_not_called()

    def _close_between_press_and_release(self, fn: str, act):
        lib = x11._xtst()
        real, sent, raised = getattr(lib, fn), [], []
        closer: list[threading.Thread] = []

        def recording(h, code, down, delay):
            sent.append((code, down))
            if down and not closer:
                c = threading.Thread(target=self.d.close, daemon=True)
                closer.append(c)
                c.start()
                self.assertTrue(wait_for(lambda: self.d._closed))
            return real(h, code, down, delay)

        with mock.patch.object(lib, fn, side_effect=recording):
            try:
                act()
            except BaseException as e:  # noqa: BLE001
                raised.append(e)
        closer[0].join(10)
        self.assertFalse(closer[0].is_alive())
        return sent, raised

    def test_a_close_mid_stroke_still_releases_the_key(self):
        _pid, w = self.entry("one")
        self.d.click(*entry_centre(w))
        sent, raised = self._close_between_press_and_release(
            "XTestFakeKeyEvent", lambda: self.d.type_text("ab")
        )
        self.assertEqual(len(sent), 2)
        self.assertEqual([down for _, down in sent], [1, 0])
        self.assertEqual(sent[0][0], sent[1][0])
        self.assertEqual([type(e) for e in raised], [x11.Gone])

    def test_a_close_mid_stroke_still_releases_a_held_modifier(self):
        _pid, w = self.entry("one")
        self.d.click(*entry_centre(w))
        sent, raised = self._close_between_press_and_release(
            "XTestFakeKeyEvent", lambda: self.d.key("ctrl+a")
        )
        ctrl, a = sent[0][0], sent[1][0]
        self.assertEqual(sent, [(ctrl, 1), (a, 1), (a, 0), (ctrl, 0)])
        self.assertEqual(raised, [])

    def test_a_close_mid_click_still_releases_the_button(self):
        sent, raised = self._close_between_press_and_release(
            "XTestFakeButtonEvent", lambda: self.d.click(10, 10, count=2)
        )
        # A click begun is a click finished: both presses, both
        # releases.
        self.assertEqual(sent, [(1, 1), (1, 0), (1, 1), (1, 0)])
        self.assertEqual(raised, [])

    def test_a_close_with_nothing_in_flight_restores_and_closes(self):
        _pid, w = self.entry("one")
        before = self.keymap()
        self.d.click(*entry_centre(w))
        self.d.type_text("é")
        x = x11._x11()
        with mock.patch.object(
            x, "XCloseDisplay", wraps=x.XCloseDisplay
        ) as closed:
            self.d.close()
        closed.assert_called_once()
        self.assertEqual(self.keymap(), before)

    def test_every_call_on_a_closed_display_is_gone(self):
        self.d.close()
        for name, act in (
            ("size", lambda: self.d.size()),
            ("capture", lambda: self.d.capture()),
            ("windows", lambda: self.d.windows()),
            ("under_pointer", lambda: self.d.under_pointer()),
            ("focused", lambda: self.d.focused()),
            ("focus", lambda: self.d.focus(1)),
            ("raise_window", lambda: self.d.raise_window(1)),
            ("move", lambda: self.d.move(1, 1)),
            ("click", lambda: self.d.click(1, 1)),
            ("scroll", lambda: self.d.scroll(1, 1, 1)),
            ("key", lambda: self.d.key("Return")),
            ("type_text", lambda: self.d.type_text("a")),
        ):
            with self.subTest(name), self.assertRaises(x11.Gone):
                act()


class TwoWindows(_Screen):
    """Two entries, "first" then "second", on a screen with no window manager."""

    def setUp(self):
        super().setUp()
        self.first_pid, self.first = self.entry("first")
        self.second_pid, self.second = self.entry("second")
        settled = wait_for(
            lambda: getattr(self.d.focused(), "title", None) == "second",
            MAP_WALL,
        )
        self.assertTrue(settled, "the second window never took the focus")

    def test_both_are_listed_and_the_later_one_is_in_front(self):
        self.assertEqual([w.title for w in self.d.windows()][-1], "second")
        self.assertIn("first", [w.title for w in self.d.windows()])

    def test_keys_go_to_the_window_given_focus(self):
        # Each zenity entry opens with its own field focused, so the
        # window that holds the keyboard is the whole of the aim.
        self.d.focus(self.first.xid)
        self.assertEqual(self.d.focused().title, "first")
        self.d.type_text("to the first")
        self.d.key("Return")
        self.assertEqual(self.answer(self.first_pid), "to the first")
        self.assertEqual(
            [pid for pid, _, _ in wait_for(self.s.exited, TEXT_WALL)],
            [self.first_pid],
        )
        self.assertIsNotNone(by_title(self.d, "second"))
        self.assertEqual(self.s.log(self.second_pid).read_text(), "")
        # And the other way.
        self.d.focus(self.second.xid)
        self.assertEqual(self.d.focused().title, "second")
        self.d.type_text("to the second")
        self.d.key("Return")
        self.assertEqual(self.answer(self.second_pid), "to the second")

    def test_a_window_that_is_not_there_cannot_be_given_focus(self):
        before = self.d.focused()
        with self.assertRaisesRegex(ValueError, str(0x1FFFFFF0)):
            self.d.focus(0x1FFFFFF0)
        self.assertEqual(self.d.focused(), before)

    def test_a_window_that_is_not_there_cannot_be_raised(self):
        with self.assertRaisesRegex(ValueError, str(0x1FFFFFF0)):
            self.d.raise_window(0x1FFFFFF0)
        # The control: a real raise still passes, and is on top after
        # it.
        self.d.raise_window(self.first.xid)
        self.assertEqual(self.d.windows()[-1].title, "first")

    def test_a_raised_window_takes_a_click_that_the_window_over_it_would_have(
        self,
    ):
        first = by_title(self.d, "first")
        ok = ok_button(first)
        # The control: before the raise, that point is the second's.
        self.d.move(*ok)
        self.assertEqual(self.d.under_pointer().title, "second")
        self.d.raise_window(first.xid)
        self.assertEqual(self.d.under_pointer().title, "first")
        self.d.click(*ok)
        self.assertEqual(
            [
                (pid, code)
                for pid, code, _ in wait_for(self.s.exited, TEXT_WALL)
            ],
            [(self.first_pid, 0)],
        )
        self.assertIsNotNone(by_title(self.d, "second"))
        self.assertEqual(self.s.log(self.second_pid).read_text(), "")


class AnInterruptStopsAType(_Screen):
    """Esc on a long `type`: a stop that is not a close."""

    # Thirty characters the default map lacks, on its nineteen free keys:
    # the last eleven are rebinds, each behind a settle.
    TEXT = "".join(chr(c) for c in range(0x4E00, 0x4E00 + 30))

    def started(self):
        """A focused entry with one key already lent, so the room is known
        before the act; (pid, room)."""
        pid, w = self.entry("one")
        self.d.click(*entry_centre(w))
        self.d.type_text("é")
        return pid, len(self.d._spare) + len(self.d._lent)

    def balanced(self, sent) -> None:
        down: dict[int, int] = {}
        for code, is_down in sent:
            down[code] = down.get(code, 0) + (1 if is_down else -1)
            self.assertIn(down[code], (0, 1), sent)
        self.assertEqual({c: n for c, n in down.items() if n}, {}, sent)

    def test_an_interrupt_after_the_first_stroke_stops_the_piece_clean(self):
        before = self.keymap()
        pid, room = self.started()
        sent: list[tuple[int, int]] = []
        real_fake, real_press = x11.Display._fake, x11.Display._press

        def fake(d, name, *args):
            if name == "XTestFakeKeyEvent":
                sent.append((args[0], args[1]))
            return real_fake(d, name, *args)

        def press(d, held, code):
            real_press(d, held, code)
            d.interrupt()

        start = time.monotonic()
        with (
            mock.patch.object(x11.Display, "_fake", fake),
            mock.patch.object(x11.Display, "_press", press),
            self.assertRaises(x11.Interrupted) as cm,
        ):
            self.d.type_text(self.TEXT)
        self.assertLess(time.monotonic() - start, 1.0)
        self.assertEqual(cm.exception.typed, 1)
        self.balanced(sent)
        self.assertEqual(len(self.d._spare) + len(self.d._lent), room)
        self.assertEqual(self.d.in_xlib, 0)
        self.assertTrue(self.s.alive)
        # The control: resumed, the rest of the piece goes whole.
        self.d.resume()
        self.d.type_text(self.TEXT[1:])
        self.d.key("Return")
        self.assertEqual(self.answer(pid), "é" + self.TEXT)
        self.d.close()
        self.assertEqual(self.keymap(), before)

    def test_an_interrupt_during_a_rebind_settle_returns_at_once(self):
        """From another thread, the way Esc arrives, inside the stretch where
        every stroke waits on a settle."""
        before = self.keymap()
        pid, room = self.started()
        self.enterContext(mock.patch.object(x11, "_REBIND_SETTLE", 5.0))
        text = "".join(chr(c) for c in range(0x4E00, 0x4E00 + 120))
        raised = []

        def typing():
            try:
                self.d.type_text(text)
            except BaseException as e:  # noqa: BLE001
                raised.append(e)

        t = threading.Thread(target=typing, daemon=True)
        t.start()
        self.assertTrue(
            wait_for(lambda: self.d._spare == [] and len(self.d._lent) > 1)
        )
        time.sleep(0.5)  # inside the first five-second settle
        start = time.monotonic()
        self.d.interrupt()
        t.join(TEXT_WALL)
        self.assertFalse(t.is_alive())
        self.assertLess(time.monotonic() - start, 1.0)
        self.assertEqual([type(e) for e in raised], [x11.Interrupted])
        typed = raised[0].typed
        self.assertGreater(typed, 0)
        self.assertLess(typed, len(text))
        self.assertEqual(len(self.d._spare) + len(self.d._lent), room)
        self.assertTrue(self.s.alive)
        self.d.resume()
        self.d.key("Return")
        self.assertEqual(self.answer(pid), "é" + text[:typed])
        self.d.close()
        self.assertEqual(self.keymap(), before)

    def test_an_interrupt_reaches_nothing_but_keys(self):
        """A look, a click and a move are not acts Esc has to cut short; they
        answer as before while it stands, and a key is refused at its first
        stroke with nothing sent."""
        self.d.interrupt()
        self.addCleanup(self.d.resume)
        self.d.windows()
        self.d.move(5, 5)
        with self.assertRaises(x11.Interrupted) as cm:
            self.d.key("Return")
        self.assertEqual(cm.exception.typed, 0)


def setUpModule():  # noqa: N802
    """The session hooks and the screen's stop flag as they are at import,
    whatever sorted before this module (`tests/replhooks.py`)."""
    replhooks.pristine()


if __name__ == "__main__":
    unittest.main()
