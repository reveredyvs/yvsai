"""The clipboard: OSC 52 through the one door, and the desktop's own tool."""

from __future__ import annotations

import base64
import os
import stat
import tempfile
import time
import unittest
from pathlib import Path

from yvsai.ui import clipboard, links


class _Recorder:
    def __init__(self):
        self.out: list[tuple[str, str]] = []

    def write(self, data):
        self.out.append(("w", data))

    def write_raw(self, data):
        self.out.append(("r", data))

    def flush(self):
        self.out.append(("f", ""))


class TheSequence(unittest.TestCase):
    def test_osc_52_carries_the_text_as_base64(self):
        seq = clipboard.osc52("héllo\nworld")
        self.assertTrue(seq.startswith("\x1b]52;c;"))
        self.assertTrue(seq.endswith("\x1b\\"))
        body = seq[len("\x1b]52;c;") : -2]
        self.assertEqual(base64.b64decode(body).decode(), "héllo\nworld")

    def test_the_door_writes_it_and_nothing_else(self):
        rec = _Recorder()
        out = links.guard(rec)
        out.write_clipboard(clipboard.osc52("abc"))
        self.assertIn(("r", clipboard.osc52("abc")), rec.out)
        self.assertEqual(rec.out[-1], ("f", ""))
        # A title, a hyperlink, any other OSC: refused by the door.
        for bad in (
            "\x1b]0;title\x07",
            "\x1b]52;c;abc\x07\x1b]0;x\x07",
            "\x1b]52;c;not base64!\x1b\\",
            "\x1b]52;p;?\x1b\\",
        ):
            rec.out.clear()
            out.write_clipboard(bad)
            self.assertEqual(rec.out, [], repr(bad))

    def test_the_guard_still_drops_one_handed_to_write_raw(self):
        rec = _Recorder()
        out = links.guard(rec)
        out.write_raw(clipboard.osc52("abc"))
        self.assertEqual(rec.out, [])

    def test_an_open_link_cell_is_closed_before_it(self):
        rec = _Recorder()
        out = links.guard(rec)
        text = links.mark("a", "https://e.com/x")
        tid = text[1 : text.index("\x02")]
        out.write_raw(tid)
        out.write_clipboard(clipboard.osc52("abc"))
        raws = [d for k, d in rec.out if k == "r"]
        self.assertEqual(raws[-1], clipboard.osc52("abc"))
        self.assertEqual(raws[-2], links.CLOSE)


class TheText(unittest.TestCase):
    def test_control_characters_go_and_nothing_else_does(self):
        # The user's own screen, so nothing is redacted from it
        got = clipboard.scrub("a\x1b[31mb\x07c\td\r\ne\x9bf\x00g\x7f")
        self.assertEqual(got, "a[31mbc\td\nefg")

    def test_a_lone_carriage_return_is_a_line(self):
        self.assertEqual(clipboard.scrub("a\rb"), "a\nb")


class _Bin(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.bin = self.dir / "bin"
        self.bin.mkdir()

    def tool(self, name: str, body: str) -> None:
        p = self.bin / name
        p.write_text("#!/bin/sh\n" + body)
        p.chmod(p.stat().st_mode | stat.S_IEXEC)

    def which(self, name):
        p = self.bin / name
        return str(p) if p.exists() else None


class WhichTool(_Bin):
    def test_wayland_is_wl_copy(self):
        for n in ("wl-copy", "wl-paste", "xclip", "xsel"):
            self.tool(n, "exit 0\n")
        env = {"XDG_SESSION_TYPE": "wayland", "WAYLAND_DISPLAY": "wayland-0"}
        self.assertEqual(clipboard.copy_argv(env, self.which)[0], "wl-copy")
        self.assertEqual(clipboard.paste_argv(env, self.which)[0], "wl-paste")

    def test_x11_is_xclip_then_xsel(self):
        for n in ("wl-copy", "wl-paste", "xclip", "xsel"):
            self.tool(n, "exit 0\n")
        env = {"XDG_SESSION_TYPE": "x11", "DISPLAY": ":1"}
        self.assertEqual(clipboard.copy_argv(env, self.which)[0], "xclip")
        os.remove(self.bin / "xclip")
        self.assertEqual(clipboard.copy_argv(env, self.which)[0], "xsel")
        self.assertEqual(clipboard.paste_argv(env, self.which)[0], "xsel")

    def test_xwayland_asks_the_session_type(self):
        # Both display variables set: the session says which clipboard
        # is the one the user's applications read.
        for n in ("wl-copy", "xclip"):
            self.tool(n, "exit 0\n")
        env = {"DISPLAY": ":0", "WAYLAND_DISPLAY": "wayland-0"}
        env["XDG_SESSION_TYPE"] = "x11"
        self.assertEqual(clipboard.copy_argv(env, self.which)[0], "xclip")
        env["XDG_SESSION_TYPE"] = "wayland"
        self.assertEqual(clipboard.copy_argv(env, self.which)[0], "wl-copy")

    def test_no_display_is_no_tool(self):
        self.tool("xclip", "exit 0\n")
        self.assertIsNone(clipboard.copy_argv({}, self.which))
        self.assertIsNone(clipboard.paste_argv({}, self.which))


class Copying(_Bin):
    def test_the_tool_gets_the_text_and_is_not_waited_for(self):
        got = self.dir / "got.txt"
        self.tool("xclip", f'cat > "{got}"\nsleep 30\n')
        env = {"DISPLAY": ":9", "XDG_SESSION_TYPE": "x11"}
        rec = _Recorder()
        t0 = time.monotonic()
        used = clipboard.write(
            "one\ntwo", out=links.guard(rec), env=env, which=self.which
        )
        self.assertLess(time.monotonic() - t0, 1.0)
        self.assertEqual(used, ["terminal", "xclip"])
        end = time.time() + 5
        while time.time() < end and not (got.exists() and got.read_text()):
            time.sleep(0.05)
        self.assertEqual(got.read_text(), "one\ntwo")
        self.assertIn(("r", clipboard.osc52("one\ntwo")), rec.out)

    def test_with_no_tool_the_terminal_alone(self):
        rec = _Recorder()
        used = clipboard.write(
            "x", out=links.guard(rec), env={}, which=self.which
        )
        self.assertEqual(used, ["terminal"])

    def test_reading_asks_the_session_s_tool(self):
        self.tool("xclip", 'printf "from the desktop"\n')
        env = {"DISPLAY": ":9", "XDG_SESSION_TYPE": "x11"}
        self.assertEqual(
            clipboard.read(env=env, which=self.which), "from the desktop"
        )

    def test_a_tool_that_fails_reads_as_nothing(self):
        self.tool(
            "xclip", "echo 'Error: target STRING not available' >&2\nexit 1\n"
        )
        env = {"DISPLAY": ":9", "XDG_SESSION_TYPE": "x11"}
        self.assertIsNone(clipboard.read(env=env, which=self.which))


class Bounds(_Bin):
    """OSC 52 past about a megabyte is refused or cut by many terminals, so it
    is not written and the toast says so."""

    env = {"DISPLAY": ":9", "XDG_SESSION_TYPE": "x11"}

    def test_a_copy_too_large_for_osc_52_skips_the_terminal(self):
        big = "x" * (clipboard.OSC52_MAX // 4 * 3 + 10)
        self.assertTrue(clipboard.too_large(big))
        rec = _Recorder()
        used = clipboard.write(
            big, out=links.guard(rec), env={}, which=self.which
        )
        self.assertEqual(used, [])
        self.assertFalse(any(k == "r" for k, _ in rec.out))
        # The control: a small one goes.
        self.assertFalse(clipboard.too_large("small"))

    def test_a_read_past_the_cap_is_refused(self):
        self.tool(
            "xclip",
            f"head -c {clipboard.PASTE_MAX + 100} /dev/zero | tr '\\0' a\n",
        )
        with self.assertRaises(clipboard.TooLarge):
            clipboard.read(env=self.env, which=self.which)

    def test_a_reader_that_never_answers_is_not_waited_for(self):
        self.tool("xclip", "sleep 30\n")
        t0 = time.monotonic()
        self.assertIsNone(clipboard.read(env=self.env, which=self.which))
        self.assertLess(time.monotonic() - t0, clipboard.READ_WAIT + 1.0)


if __name__ == "__main__":
    unittest.main()
