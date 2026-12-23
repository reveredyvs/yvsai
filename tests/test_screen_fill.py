"""The private screen reads as a desktop: a dark grey backdrop, and the window
`screen_open` names is resized to fill the screen.
"""

from __future__ import annotations

import shlex
import threading
import time
from unittest import mock

from tests import replhooks, screenrig
from tests import test_screen_act as acting
from tests import test_screen_tree as stage
from yvsai.core.screen import private, tree, x11
from yvsai.tools import screen as screen_tool
from yvsai.tools.permissions import DENIAL_MESSAGE
from yvsai.tools.screen import ScreenOpen

# A bare X client: no toolkit, so no accessibility tree, and no process named
# unless asked.
_XWIN = r"""
import ctypes, os, sys, time
title, w, h = sys.argv[1], int(sys.argv[2]), int(sys.argv[3])
opts = dict(o.split("=", 1) for o in sys.argv[4:])
X = ctypes.CDLL("libX11.so.6")
P, UL, I, UI = ctypes.c_void_p, ctypes.c_ulong, ctypes.c_int, ctypes.c_uint
X.XOpenDisplay.restype = P
X.XOpenDisplay.argtypes = [ctypes.c_char_p]
X.XDefaultRootWindow.restype = UL
X.XDefaultRootWindow.argtypes = [P]
X.XCreateSimpleWindow.restype = UL
X.XCreateSimpleWindow.argtypes = [P, UL, I, I, UI, UI, UI, UL, UL]
X.XInternAtom.restype = UL
X.XInternAtom.argtypes = [P, ctypes.c_char_p, I]
X.XChangeProperty.argtypes = [P, UL, UL, UL, I, I, P, I]
X.XStoreName.argtypes = [P, UL, ctypes.c_char_p]
X.XMapWindow.argtypes = [P, UL]
X.XMapSubwindows.argtypes = [P, UL]
X.XSync.argtypes = [P, I]
X.XPending.argtypes = [P]


class Attrs(ctypes.Structure):
    _fields_ = [
        ("background_pixmap", UL), ("background_pixel", UL),
        ("border_pixmap", UL), ("border_pixel", UL),
        ("bit_gravity", I), ("win_gravity", I), ("backing_store", I),
        ("backing_planes", UL), ("backing_pixel", UL), ("save_under", I),
        ("event_mask", ctypes.c_long), ("do_not_propagate_mask", ctypes.c_long),
        ("override_redirect", I), ("colormap", UL), ("cursor", UL),
    ]


X.XChangeWindowAttributes.argtypes = [P, UL, UL, ctypes.POINTER(Attrs)]
d = X.XOpenDisplay(None)
if not d:
    sys.exit(3)
root = X.XDefaultRootWindow(d)


def atom(name):
    return X.XInternAtom(d, name.encode(), 0)


def longs(win, prop, kind, values):
    arr = (ctypes.c_long * len(values))(*values)
    X.XChangeProperty(d, win, atom(prop), atom(kind), 32, 0, arr, len(values))


def pair(text):
    a, b = text.split("x")
    return int(a), int(b)


def make(name, x, y):
    win = X.XCreateSimpleWindow(d, root, x, y, w, h, 0, 0, 0x2060A0)
    for i, rgb in enumerate((0xC03020, 0x20A040, 0xD0B020, 0x8040C0, 0x20B0C0)):
        X.XCreateSimpleWindow(d, win, 10 + i * 30, 10, 24, 60, 0, 0, rgb)
    X.XMapSubwindows(d, win)
    raw = name.encode()
    X.XChangeProperty(d, win, atom("_NET_WM_NAME"), atom("UTF8_STRING"), 8, 0,
                      raw, len(raw))
    X.XStoreName(d, win, raw)
    if "type" in opts:
        longs(win, "_NET_WM_WINDOW_TYPE", "ATOM",
              [atom("_NET_WM_WINDOW_TYPE_" + t) for t in opts["type"].split(",")])
    if "transient" in opts:
        owner = X.XCreateSimpleWindow(d, root, 0, 0, 50, 50, 0, 0, 0)
        longs(win, "WM_TRANSIENT_FOR", "WINDOW", [owner])
    if "min" in opts or "max" in opts:
        hints = [0] * 18
        if "min" in opts:
            hints[0] |= 0x10
            hints[5], hints[6] = pair(opts["min"])
        if "max" in opts:
            hints[0] |= 0x20
            hints[7], hints[8] = pair(opts["max"])
        longs(win, "WM_NORMAL_HINTS", "WM_SIZE_HINTS", hints)
    if "pid" in opts:
        longs(win, "_NET_WM_PID", "CARDINAL", [os.getpid()])
    if "popup" in opts:
        a = Attrs()
        a.override_redirect = 1
        X.XChangeWindowAttributes(d, win, 1 << 9, ctypes.byref(a))
    X.XMapWindow(d, win)
    return win


make(title, 40, 30)
if "two" in opts:
    make(title + " 2", 300, 30)
X.XSync(d, 0)
deadline = time.monotonic() + 300
while time.monotonic() < deadline:
    X.XPending(d)
    time.sleep(0.1)
"""

# A GTK 3 form whose default button sends: Return anywhere in it presses
# "Send". Everything it does goes to its log.
_SENDER = r"""
import gi
gi.require_version("Gtk", "3.0")
from gi.repository import GLib, Gtk

GLib.set_prgname("sender")


def say(msg):
    print(msg, flush=True)


win = Gtk.Window(title="Sender")
win.set_default_size(320, 160)
box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
win.add(box)
entry = Gtk.Entry()
entry.set_activates_default(True)
box.pack_start(entry, False, False, 0)
send = Gtk.Button(label="Send")
send.set_can_default(True)
send.connect("clicked", lambda w: say("pressed:Send"))
box.pack_start(send, False, False, 0)
cancel = Gtk.Button(label="Cancel")
cancel.connect("clicked", lambda w: say("pressed:Cancel"))
box.pack_start(cancel, False, False, 0)
win.connect("destroy", Gtk.main_quit)
win.show_all()
send.grab_default()
entry.grab_focus()
Gtk.main()
"""

OWN = (200, 150)


class _Filling(acting._Live):
    """A fenced screen under yolo, and `screen_open` on it."""

    def setUp(self):
        super().setUp()
        acting.mode("yolo")
        self.opener = ScreenOpen()
        self.opener.approval_hook = self.hook
        self.start()
        self.d = self.s.display
        self.screen = self.d.size()
        self.work = acting.work_dir()
        (self.work / "xwin.py").write_text(_XWIN)

    def command(self, title: str, *opts: str) -> list[str]:
        w, h = OWN
        return [
            "/usr/bin/python3",
            "-I",
            "xwin.py",
            title,
            str(w),
            str(h),
            *opts,
        ]

    def open(self, title: str, *opts: str) -> str:
        """Through the tool, as the model starts a program."""
        argv = " ".join(shlex.quote(a) for a in self.command(title, *opts))
        return self.opener.run(
            command=f"cd {shlex.quote(str(self.work))} && exec {argv}"
        )

    def spawn(self, title: str, *opts: str):
        """Past the tool: a window nobody resized."""
        self.s.spawn(self.command(title, *opts), cwd=str(self.work))
        got = screenrig.wait_for(lambda: self.titled(title), 15)
        self.assertTrue(got, f"{title!r} was never mapped")
        return got[0]

    def titled(self, title: str) -> list:
        return [w for w in self.d.windows() if w.title == title]

    def place(self, title: str) -> tuple[int, int, int, int]:
        (w,) = self.titled(title)
        return (w.x, w.y, w.w, w.h)

    def whole(self) -> tuple[int, int, int, int]:
        return (0, 0, *self.screen)


class TheBackdrop(_Filling):
    def test_an_empty_screen_is_dark_grey_and_not_black(self):
        r, g, b = private.BACKDROP
        self.assertTrue(r == g == b, "a grey has no colour in it")
        self.assertTrue(0x20 <= r <= 0x60, "dark, and not black")
        w, h, rgb = self.d.capture()
        self.assertEqual((w, h), private.SIZE)
        self.assertEqual(rgb, bytes(private.BACKDROP) * (w * h))

    def test_it_is_still_there_under_a_window_that_has_gone(self):
        """A property of the root, which the server paints again: not a picture
        drawn once that the first window wipes."""
        self.spawn("passing")
        w = self.titled("passing")[0]
        self.d.place(w.xid, -500, -500, 20, 20)
        self.assertTrue(
            screenrig.wait_for(
                lambda: (
                    self.d.capture()[2]
                    == bytes(private.BACKDROP)
                    * (self.screen[0] * self.screen[1])
                )
            )
        )


class WhatAWindowSaysOfItself(_Filling):
    def test_a_bare_window_says_nothing(self):
        w = self.spawn("bare")
        self.assertEqual(self.d.shape(w.xid), x11.Shape((), False, None, None))

    def test_its_kind_its_owner_and_its_limits(self):
        for opts, want in (
            (("type=DIALOG",), x11.Shape(("dialog",), False, None, None)),
            (
                ("type=DIALOG,NORMAL",),
                x11.Shape(("dialog", "normal"), False, None, None),
            ),
            (("transient=1",), x11.Shape((), True, None, None)),
            (("min=120x90",), x11.Shape((), False, (120, 90), None)),
            (
                ("min=120x90", "max=640x480"),
                x11.Shape((), False, (120, 90), (640, 480)),
            ),
        ):
            with self.subTest(opts=opts):
                w = self.spawn("says " + " ".join(opts), *opts)
                self.assertEqual(self.d.shape(w.xid), want)

    def test_a_window_that_has_gone_says_nothing_and_raises_nothing(self):
        self.assertEqual(
            self.d.shape(0x7FFFFFF0), x11.Shape((), False, None, None)
        )

    def test_place_moves_and_sizes_it(self):
        w = self.spawn("placed")
        self.d.place(w.xid, 11, 22, 333, 244)
        self.assertTrue(
            screenrig.wait_for(
                lambda: self.place("placed") == (11, 22, 333, 244)
            )
        )
        for bad in ((0, 0, 0, 10), (0, 0, 10, -1), (0, 0, 70000, 10)):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.d.place(w.xid, *bad)


class TheWindowOpenedFillsTheScreen(_Filling):
    def test_an_ordinary_window_is_resized_to_the_whole_screen(self):
        out = self.open("plain")
        self.assertIn('window "plain" is up, filling the screen.', out)
        self.assertEqual(self.place("plain"), self.whole())

    def test_one_that_names_its_process_is_too(self):
        out = self.open("named", "pid=1")
        self.assertIn("filling the screen", out)
        self.assertEqual(self.place("named"), self.whole())

    def test_what_is_not_an_application_window_keeps_its_size(self):
        sw, sh = self.screen
        for i, opts in enumerate(
            (
                ("type=DIALOG",),
                ("type=DIALOG,NORMAL",),
                ("type=UTILITY",),
                ("type=SPLASH",),
                ("transient=1",),
                ("popup=1",),
                # Its own limits: smaller than the screen,
                # fixed, or with a least size the screen cannot
                # give.
                ("max=640x480",),
                (f"max={sw}x{sh - 1}",),
                ("min=200x150", "max=200x150"),
                (f"min={sw + 1}x100",),
            )
        ):
            with self.subTest(opts=opts):
                title = f"kept {i}"
                out = self.open(title, *opts)
                self.assertIn(f'window "{title}" is up', out)
                self.assertNotIn("filling", out)
                self.assertEqual(self.place(title), (40, 30, *OWN))

    def test_limits_the_screen_fits_inside_do_not_stop_it(self):
        sw, sh = self.screen
        out = self.open("roomy", "min=100x80", f"max={sw}x{sh}")
        self.assertIn("filling the screen", out)
        self.assertEqual(self.place("roomy"), self.whole())

    def test_of_two_windows_of_one_program_one_is_filled(self):
        """Never two of one process at one size: `tree.matching` tells a
        program's windows apart by exactly that."""
        out = self.open("pair", "two=1", "pid=1")
        self.assertIn("filling the screen", out)
        places = sorted([self.place("pair"), self.place("pair 2")])
        self.assertEqual(len([p for p in places if p == self.whole()]), 1)
        self.assertEqual(len([p for p in places if p[2:] == OWN]), 1)

    def test_a_second_window_of_that_program_keeps_its_size_later_too(self):
        self.open("first", "pid=1")
        self.assertEqual(self.place("first"), self.whole())
        # The same process cannot be started twice
        (w,) = self.titled("first")
        other = x11.Window(99, "second", 40, 30, *OWN, w.pid)
        self.assertFalse(
            screen_tool._fills(
                other,
                x11.Shape((), False, None, None),
                self.screen,
                [w, other],
            )
        )
        alone = x11.Window(99, "second", 40, 30, *OWN, (w.pid or 0) + 1)
        self.assertTrue(
            screen_tool._fills(
                alone,
                x11.Shape((), False, None, None),
                self.screen,
                [w, alone],
            )
        )

    def test_with_no_process_named_the_title_stands_in_for_it(self):
        out = self.open("twin")
        self.assertIn("filling the screen", out)
        out = self.open("twin")
        self.assertNotIn("filling", out)
        places = sorted((w.x, w.y, w.w, w.h) for w in self.titled("twin"))
        self.assertEqual(places, sorted([self.whole(), (40, 30, *OWN)]))


class ARealProgramFilled(_Filling):
    def setUp(self):
        super().setUp()
        if not acting._gtk3():
            self.skipTest("the system python has no GTK 3 through gi")

    def start_gtk(self, script: str, name: str, *args: str) -> str:
        (self.work / name).write_text(script)
        argv = " ".join(shlex.quote(a) for a in (name, *args))
        return self.opener.run(
            command=f"cd {shlex.quote(str(self.work))} && "
            f"exec /usr/bin/python3 -I {argv}"
        )

    def pid_of(self, out: str) -> int:
        return int(out.split("(pid ", 1)[1].split(")", 1)[0])

    def test_the_tree_and_x_agree_about_it_when_the_call_returns(self):
        out = self.start_gtk(acting._RIG, "rig_gtk3.py", "rig")
        self.assertIn('window "rig" is up, filling the screen.', out)
        (w,) = self.titled("rig")
        self.assertEqual((w.x, w.y, w.w, w.h), self.whole())
        tops, whole = self.s.tree.tops()
        self.assertTrue(whole)
        self.assertTrue(tree.matching(tops, w.title, (w.w, w.h), w.pid), tops)

    def test_its_elements_are_listed_and_a_click_on_one_lands(self):
        out = self.start_gtk(acting._RIG, "rig_gtk3.py", "rig")
        pid = self.pid_of(out)
        ids = self.looked("rig", 'push button "Cancel"')
        out = self.act.run(act="click", element=ids['push button "Cancel"'])
        self.assertIn('clicked push button "Cancel"', out)
        self.assertTrue(
            screenrig.wait_for(lambda: "pressed:Cancel" in self.log(pid), 10),
            self.log(pid),
        )

    def test_return_at_once_still_asks_about_the_default_send(self):
        """The guard, with nothing looked at first: the window was resized a
        moment ago, and what Return reaches in it is still read."""
        out = self.start_gtk(_SENDER, "sender.py")
        self.assertIn("filling the screen", out)
        pid = self.pid_of(out)
        self.hook.answer = "deny"
        out = self.act.run(act="key", key="Return")
        self.assertEqual(out, DENIAL_MESSAGE)
        ((card, _),) = self.hook.asked
        self.assertIn("sends something", card)
        self.assertNotIn("pressed:", self.log(pid))

    def test_a_click_at_a_point_in_it_is_judged_too(self):
        out = self.start_gtk(_SENDER, "sender.py")
        pid = self.pid_of(out)
        ids = self.looked("Sender", 'push button "Send"')
        self.assertIn('push button "Send"', ids)
        nodes = screen_tool._last_look[1]
        node = next(n for n in nodes.values() if n.name == "Send")
        x, y, w, h = self.s.tree.spot(node)
        self.hook.answer = "deny"
        out = self.act.run(act="click", x=x + w // 2, y=y + h // 2)
        self.assertEqual(out, DENIAL_MESSAGE)
        self.assertNotIn("pressed:", self.log(pid))


class AProgramThatDoesNotFollow(_Filling):
    """Its own account of the window stays at the old size, or it gives none:
    the window is put back, so nothing is left that X and the program describe
    differently."""

    def setUp(self):
        screenrig.need_tree()
        super().setUp()

    def stuck(self, title: str):
        def tops(_tree):
            return (
                [(w.pid, w.title, OWN) for w in self.titled(title)],
                True,
            )

        return mock.patch.object(tree.Tree, "tops", tops)

    def test_the_call_waits_for_the_account_and_then_keeps_the_resize(self):
        """Stale three times and then true."""
        asked = []

        def tops(_tree):
            asked.append(1)
            size = OWN if len(asked) <= 3 else self.screen
            return [(w.pid, w.title, size) for w in self.titled("slow")], True

        with mock.patch.object(tree.Tree, "tops", tops):
            out = self.open("slow", "pid=1")
        self.assertIn("filling the screen", out)
        self.assertGreater(len(asked), 3)
        self.assertEqual(self.place("slow"), self.whole())

    def test_it_is_put_back_as_it_was_and_the_result_says_so(self):
        with (
            self.stuck("stuck"),
            mock.patch.object(screen_tool, "_FILL_WAIT", 0.4),
        ):
            out = self.open("stuck", "pid=1")
        self.assertIn('window "stuck" is up', out)
        self.assertNotIn("filling", out)
        self.assertIn("kept its own size", out)
        self.assertIn("did not follow a resize", out)
        # Back at its own size the two agree again, so nothing more
        # needs saying.
        self.assertNotIn("ook before", out)
        self.assertEqual(self.place("stuck"), (40, 30, *OWN))

    def test_one_still_apart_after_it_is_put_back_is_said(self):
        """An account that says the screen's size whatever X says: apart from X
        once the window is back at its own size."""

        def wrong(_tree):
            return (
                [(w.pid, w.title, (7, 7)) for w in self.titled("apart")],
                True,
            )

        with (
            mock.patch.object(tree.Tree, "tops", wrong),
            mock.patch.object(screen_tool, "_FILL_WAIT", 0.3),
        ):
            out = self.open("apart", "pid=1")
        self.assertIn("kept its own size", out)
        self.assertIn("did not follow a resize", out)
        self.assertIn("Look before you act on it.", out)
        self.assertEqual(self.place("apart"), (40, 30, *OWN))

    def test_a_program_that_does_not_answer_is_not_waited_out(self):
        def silent(_tree):
            raise tree.NoAnswer("silent")

        began = time.monotonic()
        with (
            mock.patch.object(tree.Tree, "tops", silent),
            mock.patch.object(screen_tool, "_FILL_WAIT", 30.0),
        ):
            out = self.open("mute", "pid=1")
        self.assertLess(time.monotonic() - began, 10)
        self.assertIn("kept its own size", out)
        self.assertIn("a program on the screen did not answer", out)
        self.assertNotIn("did not follow", out)
        self.assertEqual(self.place("mute"), (40, 30, *OWN))

    def test_an_account_that_fell_short_is_not_agreement(self):
        """Nothing listed for the window, by a tree that could not read every
        program: not "it has no structure"."""

        def short(_tree):
            return [], False

        with (
            mock.patch.object(tree.Tree, "tops", short),
            mock.patch.object(screen_tool, "_FILL_WAIT", 0.4),
        ):
            out = self.open("unsure", "pid=1")
        self.assertIn("kept its own size", out)
        self.assertIn("a program on the screen did not answer", out)
        self.assertNotIn("did not follow", out)
        self.assertEqual(self.place("unsure"), (40, 30, *OWN))

    def test_a_screen_with_no_tree_at_all_fills_it(self):
        def none(_tree):
            raise tree.NoTree("no registry")

        with mock.patch.object(tree.Tree, "tops", none):
            out = self.open("treeless", "pid=1")
        self.assertIn("filling the screen", out)
        self.assertEqual(self.place("treeless"), self.whole())

    def test_the_stop_key_ends_the_wait_and_puts_it_back(self):
        self.addCleanup(private.resume)
        timer = threading.Timer(0.5, private.abort)
        self.addCleanup(timer.cancel)
        began = time.monotonic()
        with (
            self.stuck("halted"),
            mock.patch.object(screen_tool, "_FILL_WAIT", 30.0),
        ):
            timer.start()
            out = self.open("halted", "pid=1")
        self.assertLess(time.monotonic() - began, 10)
        self.assertNotIn("filling", out)
        private.resume()
        self.assertEqual(self.place("halted"), (40, 30, *OWN))


class TheTreesOwnListOfWindows(stage._Stranger):
    """`Tree.tops` on a bus with scripted programs: what the wait reads, and
    what it costs beside a program that has stopped answering."""

    def test_every_showing_window_as_matching_reads_it(self):
        self.good()
        t = self.stage.connect()
        tops, whole = t.tops()
        self.assertTrue(whole)
        self.assertEqual(
            [(title, size) for _pid, title, size in tops],
            [("Good window", (300, 200))],
        )
        (top,) = tops
        self.assertTrue(tree.matching(tops, "Good window", (300, 200), top[0]))
        self.assertFalse(
            tree.matching(tops, "Good window", (640, 480), top[0])
        )

    def test_beside_a_silent_program_the_list_fell_short_and_says_so(self):
        self.good()
        self.stage.app(
            stage.good_tree("mute", "Mute window", "Delete"),
            lambda path, member, msg: "silent",
        )
        with mock.patch.object(tree, "_DEAF_PROBE", 0.2):
            t = self.stage.connect(timeout=1.0)
            began = time.monotonic()
            tops, whole = t.tops()
            first = time.monotonic() - began
            self.assertFalse(whole)
            self.assertEqual(
                [title for _p, title, _s in tops], ["Good window"]
            )
            # One whole timeout the first time, and the short one
            # after: a wait that asks again does not pay five
            # seconds a poll.
            began = time.monotonic()
            tops, whole = t.tops()
            again = time.monotonic() - began
        self.assertFalse(whole)
        self.assertLess(first, 2.5)
        self.assertLess(again, 0.8, (first, again))


def setUpModule():  # noqa: N802
    """The session hooks and the screen's stop flag as they are at import,
    whatever sorted before this module (`tests/replhooks.py`)."""
    replhooks.pristine()
