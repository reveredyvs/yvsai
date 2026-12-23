"""A program that grabs the X server does not hold the tools with it."""

from __future__ import annotations

import threading
import time
import unittest

from tests import screenrig
from tests import test_screen_input as inputs
from yvsai.core.screen import x11

# Holds the server for the seconds it is given, saying when it has it.
_GRABBER = r"""
import ctypes, sys, time
x = ctypes.CDLL("libX11.so.6")
x.XOpenDisplay.restype = ctypes.c_void_p
x.XOpenDisplay.argtypes = [ctypes.c_char_p]
for name in ("XGrabServer", "XUngrabServer", "XSync", "XCloseDisplay"):
    getattr(x, name).argtypes = [ctypes.c_void_p] + (
        [ctypes.c_int] if name == "XSync" else [])
d = x.XOpenDisplay(None)
assert d, "no display"
x.XGrabServer(d)
x.XSync(d, 0)
print("holding", flush=True)
time.sleep(float(sys.argv[1]))
x.XUngrabServer(d)
x.XSync(d, 0)
print("let go", flush=True)
"""

HOLD = 6.0
WALL = 2.5


def bounded(fn, seconds: float):
    """(returned in time, value) of `fn` run on a thread of its own."""
    box: dict = {}

    def run():
        try:
            box["v"] = fn()
        except BaseException as e:  # noqa: BLE001
            box["v"] = e

    t = threading.Thread(target=run, daemon=True)
    t.start()
    t.join(seconds)
    return "v" in box, box.get("v")


class AClientHoldsTheServer(inputs._Screen):
    def hold(self) -> int:
        pid = self.s.spawn(
            ["/usr/bin/python3", "-I", "-c", _GRABBER, str(HOLD)],
            cwd=self.home,
        )
        said = screenrig.wait_for(
            lambda: "holding" in self.s.log(pid).read_text(), 10
        )
        self.assertTrue(said, "the server was never grabbed")
        return pid

    def let_go(self, pid: int) -> None:
        screenrig.wait_for(
            lambda: "let go" in self.s.log(pid).read_text(), HOLD + 10
        )

    def test_the_drivers_connection_is_served_all_the_same(self):
        pid = self.hold()
        self.addCleanup(self.let_go, pid)
        began = time.monotonic()
        done, got = bounded(self.d.windows, WALL)
        self.assertTrue(
            done,
            "the window list waited behind another client's grab of the "
            "server",
        )
        self.assertIsInstance(got, list, got)
        self.assertLess(time.monotonic() - began, WALL)
        self.assertNotIn("let go", self.s.log(pid).read_text())

    def test_a_picture_and_the_pointer_are_served_too(self):
        pid = self.hold()
        self.addCleanup(self.let_go, pid)
        for name, fn in (
            ("capture", self.d.capture),
            ("move", lambda: self.d.move(5, 5)),
            ("focused", self.d.focused),
        ):
            with self.subTest(name):
                done, got = bounded(fn, WALL)
                self.assertTrue(done, f"{name} waited behind the grab")
                self.assertNotIsInstance(got, BaseException, got)
        self.assertNotIn("let go", self.s.log(pid).read_text())

    def test_a_connection_that_never_asked_does_wait(self):
        """The control: the grab is real, and what gets the driver past it is
        having asked."""
        other = x11.Display.open(self.s.number, self.s.cookie, self.s._token)
        self.addCleanup(other.close)
        pid = self.hold()
        began = time.monotonic()
        done, _ = bounded(other.windows, 1.5)
        self.assertFalse(done, "nothing was holding the server")
        self.let_go(pid)
        done, got = bounded(other.windows, 10)
        self.assertTrue(done, "the grab was never let go")
        self.assertIsInstance(got, list, got)
        self.assertGreater(time.monotonic() - began, 1.5)


def setUpModule():  # noqa: N802
    inputs.setUpModule()


if __name__ == "__main__":
    unittest.main()
