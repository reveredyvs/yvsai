from __future__ import annotations

import os
import stat
import tempfile
import time
import unittest
from pathlib import Path

from prompt_toolkit.data_structures import Point
from prompt_toolkit.mouse_events import (
    MouseButton,
    MouseEvent,
    MouseEventType,
    MouseModifier,
)

from tests.test_code_blocks import _Answer
from yvsai.ui import find

URL = "https://example.com/docs/" + "segment/" * 12 + "end"


def plain(line: str) -> str:
    return find.plain(line)


class _Clicks(_Answer):
    def setUp(self):
        super().setUp()
        from yvsai.ui import theme
        from yvsai.ui.screen import Screen

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.sc = Screen(
            theme.get(theme.DEFAULT), str(self.dir / "h"), self.tr
        )
        self.opened: list[str] = []
        self.sc.open_link = lambda target: self.opened.append(target) or True
        self.said: list[tuple] = []

        class _Toasts:
            def push(inner, *a, **kw):
                self.said.append((a, kw))

            def standing(inner):
                return None

        self.sc.toasts = _Toasts()
        self.env = dict(os.environ)
        self.addCleanup(os.environ.update, self.env)
        self.addCleanup(os.environ.clear)
        os.environ.pop("TERM_PROGRAM", None)

    def rows(self) -> list[str]:
        return self.tr._compose().split("\n")

    def where(self, needle: str) -> tuple[int, int]:
        for y, row in enumerate(self.rows()):
            x = plain(row).find(needle)
            if x >= 0:
                return y, x
        raise AssertionError(
            f"{needle!r} on no row:\n" + "\n".join(self.rows())
        )

    def event(self, kind, y, x, mods=()):
        return self.sc._on_mouse(
            MouseEvent(
                position=Point(x=x, y=y),
                event_type=kind,
                button=MouseButton.LEFT,
                modifiers=frozenset(mods),
            )
        )

    def click(self, y, x, mods=()):
        self.event(MouseEventType.MOUSE_DOWN, y, x, mods)
        return self.event(MouseEventType.MOUSE_UP, y, x, mods)


class TheCellItLandedOn(_Clicks):
    """prompt_toolkit maps a report onto a content cell by walking left to the
    nearest drawn character, and below the content onto the last row."""

    def setUp(self):
        super().setUp()
        self.tr.write("  ab\u6f22c\n")

        class _Info:
            # Row 0 drawn on screen line 5: two cells of margin,
            # `a`, `b`, a wide glyph over cells 4 and 5, then `c`
            # at 6.
            _rowcol_to_yx = {
                (0, i): (5, x) for i, x in enumerate((0, 1, 2, 3, 4, 6))
            }

        self.sc.body.render_info = _Info()

    def at(self, raw, y, x):
        self.sc._raw = raw
        try:
            return self.sc._landed(y, x)
        finally:
            self.sc._raw = None

    def test_on_a_glyph_is_the_cell(self):
        self.assertEqual(self.at((5, 2), 0, 2), "cell")

    def test_the_right_half_of_a_wide_glyph_is_the_glyph(self):
        self.assertEqual(self.at((5, 5), 0, 4), "cell")

    def test_past_the_row_s_end_is_the_row_and_not_the_cell(self):
        self.assertEqual(self.at((5, 40), 0, 5), "row")

    def test_below_the_content_is_off(self):
        self.assertEqual(self.at((9, 6), 0, 5), "off")

    def test_an_event_handed_in_directly_names_its_own_cell(self):
        self.assertEqual(self.sc._landed(0, 5), "cell")


class ButtonsOtherThanLeft(_Clicks):
    """Right is the terminal's menu and middle is X11's paste: neither opens
    nor selects here (finding 3)."""

    def press(self, kind, y, x, button):
        return self.sc._on_mouse(
            MouseEvent(
                position=Point(x=x, y=y),
                event_type=kind,
                button=button,
                modifiers=frozenset(),
            )
        )

    def test_neither_opens_an_address(self):
        self.say(f"see {URL[:40]} now\n")
        y, x = self.where("https://")
        for b in (MouseButton.RIGHT, MouseButton.MIDDLE):
            self.press(MouseEventType.MOUSE_DOWN, y, x + 3, b)
            self.press(MouseEventType.MOUSE_UP, y, x + 3, b)
        self.assertEqual(self.opened, [])
        # The control: the left button does.
        self.click(y, x + 3)
        self.assertEqual(len(self.opened), 1)

    def test_an_unknown_release_after_a_left_press_is_still_a_click(self):
        self.say(f"see {URL[:40]} now\n")
        y, x = self.where("https://")
        self.press(MouseEventType.MOUSE_DOWN, y, x + 3, MouseButton.LEFT)
        self.press(MouseEventType.MOUSE_UP, y, x + 3, MouseButton.UNKNOWN)
        self.assertEqual(len(self.opened), 1)


class AnAddressBrokenAtTheWidth(_Clicks):
    """The `https://gith` row."""

    def test_the_premise_the_address_is_on_two_rows(self):
        self.say(f"See {URL} today.\n")
        y, _ = self.where("https://example.com")
        self.assertNotIn(URL, plain(self.rows()[y]))
        self.assertIn("end", plain(self.rows()[y + 1]))

    def test_the_first_row_reads_as_the_whole_address(self):
        self.say(f"See {URL} today.\n")
        y, x = self.where("https://example.com")
        self.assertEqual(self.sc._link_at(y, x + 3), URL)

    def test_and_so_does_the_last(self):
        self.say(f"See {URL} today.\n")
        y, x = self.where("end")
        self.assertEqual(self.sc._link_at(y, x + 1), URL)

    def test_a_plain_click_on_it_opens_the_whole_address(self):
        self.say(f"See {URL} today.\n")
        y, x = self.where("https://example.com")
        self.click(y, x + 3)
        self.assertEqual(self.opened, [URL])

    def test_the_toast_names_what_is_opening_before_it_does(self):
        self.say(f"See {URL} today.\n")
        y, x = self.where("https://example.com")
        self.click(y, x + 3)
        text = " ".join(str(a) for a, _ in self.said)
        self.assertIn("opening", text)
        self.assertIn("example.com", text)


class ADoubleClick(_Clicks):
    """A double click is two clicks to this program, and opened the target
    twice, two tabs."""

    def test_opens_once(self):
        self.say(f"See {URL} today.\n")
        y, x = self.where("https://example.com")
        self.click(y, x + 3)
        self.click(y, x + 3)
        self.assertEqual(len(self.opened), 1)

    def test_another_target_still_opens(self):
        self.say("See https://example.com/a and https://example.com/b too.\n")
        y, x = self.where("https://example.com/a")
        _, x2 = self.where("https://example.com/b")
        self.click(y, x + 3)
        self.click(y, x2 + 3)
        self.assertEqual(
            self.opened, ["https://example.com/a", "https://example.com/b"]
        )


class ARowWithNoTokenOpensOnlyWhatItHolds(_Clicks):
    """Only one that ends on its row opens; one cut at the row's end opens
    nothing and says so."""

    def setUp(self):
        super().setUp()
        os.environ["YVSAI_NO_LINKS"] = "1"

    def said_text(self) -> str:
        return " ".join(
            " ".join(map(str, a)) + " " + " ".join(map(str, kw.values()))
            for a, kw in self.said
        )

    def test_an_answer_s_address_cut_at_the_width_opens_nothing(self):
        self.say(f"See {URL} today.\n")
        y, x = self.where("https://example.com")
        self.assertNotIn(URL, plain(self.rows()[y]))
        self.click(y, x + 3)
        self.assertEqual(self.opened, [])
        self.assertIn("goes on past", self.said_text())

    def test_a_reasoning_row_cut_at_a_hyphen_opens_nothing(self):
        from yvsai.ui import render

        url = "https://github.com/acmecorp/yvsai-" + "private-" * 6 + "x"
        rows = render.think_body([f"Look at {url} for it."], 60)
        self.tr.add_block("reasoning", rows, "  ✵ Think", source=[url])
        blk = next(iter(self.tr.blocks.values()))
        blk.collapsed = False
        y, x = self.where("https://github.com")
        self.assertNotIn(url, plain(self.rows()[y]))
        self.click(y, x + 3)
        self.assertEqual(self.opened, [])

    def test_an_address_whole_on_its_row_still_opens(self):
        self.say("See https://example.com/x today.\n")
        y, x = self.where("https://example.com")
        self.click(y, x + 3)
        self.assertEqual(self.opened, ["https://example.com/x"])


class AStatThatHangs(unittest.TestCase):
    def test_a_blocked_stat_is_an_answer_of_no_in_time(self):
        import threading
        from unittest import mock

        from yvsai.ui import opener

        gate = threading.Event()
        self.addCleanup(gate.set)

        def hang(_p):
            gate.wait(30)
            return True

        with mock.patch.object(opener.os.path, "exists", hang):
            t0 = time.monotonic()
            got = opener.at_cell([("", "  /net/slow/file.md")], 6)
            took = time.monotonic() - t0
        self.assertIsNone(got)
        self.assertLess(took, opener.STAT_WAIT + 1.0)


class TheToastsWords(_Clicks):
    """The toast that names what is opening never hides where it goes: the
    scheme and the whole host, in the form DNS spells it, and every character a
    terminal would not show as notation."""

    def setUp(self):
        super().setUp()
        from yvsai.ui import toasts

        self.tt = toasts.Toasts(later=lambda *a, **k: None)
        self.tt.attach(self.sc)
        self.sc.open_link = lambda target: True

    def drawn(self, target: str) -> list[str]:
        self.sc._click_open(target, 0)
        toast = self.tt.items[-1]
        rows = self.tt.rows(toast)
        return ["".join(text for _, text in row) for row in rows]

    def body(self, target: str) -> str:
        rows = self.drawn(target)[1:-1]
        return "".join(r.strip() for r in rows)

    def test_a_long_host_is_shown_whole(self):
        host = "github.com.login.session-verify.account-recovery.evil.io"
        got = self.body(f"https://{host}/settings/keys?next=1")
        self.assertIn(f"https://{host}", got)

    def test_every_row_fits_the_corner(self):
        from yvsai.ui.render import visible_len

        host = "github.com.login.session-verify.account-recovery.evil.io"
        for row in self.drawn(f"https://{host}/settings"):
            self.assertLessEqual(visible_len(row), self.tt.toast_width())

    def test_a_host_in_another_script_is_shown_as_dns_spells_it(self):
        got = self.body("https://ex\u0430mple.com/login")
        self.assertIn("xn--", got)
        self.assertNotIn("\u0430", got)

    def test_a_bidi_override_is_shown_as_notation(self):
        got = self.body("https://example.com/a\u202egnp.exe")
        self.assertIn("<U+202E>", got)
        self.assertNotIn("\u202e", got)

    def test_the_host_is_the_one_after_the_at_sign(self):
        got = self.body("https://github.com@evil.io/x")
        self.assertIn("https://evil.io", got)
        self.assertNotIn("github.com", got)

    def test_a_port_out_of_range_says_something_and_raises_nothing(self):
        got = self.body("https://\u4f8b\u3048.jp:99999/x")
        self.assertTrue(got)

    def test_a_long_path_keeps_its_end(self):
        got = self.body("/srv/" + "\u8cc7\u6599" * 30 + "/\u5831\u544a.md")
        self.assertTrue(got.endswith("\u5831\u544a.md"), got)


class TextInProse(_Clicks):
    def test_a_plain_click_on_a_path_that_exists_opens_it(self):
        p = self.dir / "notes.md"
        p.write_text("x")
        self.say(f"Wrote {p} for you.\n")
        y, x = self.where(str(p))
        self.click(y, x + 2)
        self.assertEqual(self.opened, [str(p)])

    def test_a_path_that_does_not_exist_opens_nothing_and_says_nothing(self):
        # `/help` in prose, or a path the model only imagined.
        self.say("Type /help to see the rest.\n")
        y, x = self.where("/help")
        self.click(y, x + 1)
        self.assertEqual(self.opened, [])
        self.assertEqual(self.said, [])

    def test_only_the_token_under_the_pointer(self):
        self.say("Read https://example.com/a here and nothing else.\n")
        y, x = self.where("nothing")
        self.click(y, x)
        self.click(y + 1, 2)
        self.assertEqual(self.opened, [])

    def test_a_scheme_that_is_not_web_never_opens(self):
        self.say("Run javascript:alert(1) or file:///etc/passwd now.\n")
        for needle in ("javascript", "file:"):
            y, x = self.where(needle)
            self.click(y, x + 2)
        self.assertEqual(self.opened, [])


class WhatStays(_Clicks):
    def test_a_drag_that_ends_on_an_address_opens_nothing(self):
        self.say("Read https://example.com/a here.\nAnd more prose.\n")
        y, x = self.where("example.com")
        self.event(MouseEventType.MOUSE_DOWN, y + 1, 2)
        self.event(MouseEventType.MOUSE_UP, y, x + 2)
        self.assertEqual(self.opened, [])

    def test_a_fold_head_still_folds_and_opens_nothing(self):
        p = self.dir / "chart.png"
        p.write_bytes(b"x")
        blk = self.tr.add_block("call", [f"  {p}"], f"  ⧫ Present  {p}")
        rows = self.rows()
        y = next(i for i, r in enumerate(rows) if "Present" in r)
        was = blk.collapsed
        self.click(y, plain(rows[y]).index(str(p)) + 2)
        self.assertNotEqual(blk.collapsed, was)
        self.assertEqual(self.opened, [])

    def test_in_vs_code_a_ctrl_click_is_vs_codes(self):
        # VS Code opens a link under Ctrl+click itself
        os.environ["TERM_PROGRAM"] = "vscode"
        self.say("Read https://example.com/a here.\n")
        y, x = self.where("example.com")
        self.click(y, x + 2, mods=(MouseModifier.CONTROL,))
        self.assertEqual(self.opened, [])
        self.click(y, x + 2)
        self.assertEqual(self.opened, ["https://example.com/a"])

    def test_elsewhere_a_ctrl_click_still_opens(self):
        self.say("Read https://example.com/a here.\n")
        y, x = self.where("example.com")
        self.click(y, x + 2, mods=(MouseModifier.CONTROL,))
        self.assertEqual(self.opened, ["https://example.com/a"])


class TheOpener(unittest.TestCase):
    """`open_link` itself, against an `xdg-open` of the test's making."""

    def setUp(self):
        from prompt_toolkit.application import create_app_session
        from prompt_toolkit.input import create_pipe_input
        from prompt_toolkit.output import DummyOutput

        from yvsai.ui import theme
        from yvsai.ui.screen import Screen, Transcript

        pipe = self.enterContext(create_pipe_input())
        self.enterContext(create_app_session(input=pipe, output=DummyOutput()))
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.bin = self.dir / "bin"
        self.bin.mkdir()
        self.env = dict(os.environ)
        self.addCleanup(os.environ.update, self.env)
        self.addCleanup(os.environ.clear)
        os.environ["PATH"] = f"{self.bin}{os.pathsep}{os.environ['PATH']}"
        self.sc = Screen(
            theme.get(theme.DEFAULT), str(self.dir / "h"), Transcript()
        )
        self.failed: list[tuple[str, str]] = []
        self.sc.on_open_failed = lambda t, why: self.failed.append((t, why))

    def opener(self, body: str) -> Path:
        shim = self.bin / "xdg-open"
        shim.write_text("#!/bin/sh\n" + body)
        shim.chmod(shim.stat().st_mode | stat.S_IEXEC)
        return shim

    def wait_for(self, cond, secs=5.0):
        end = time.time() + secs
        while time.time() < end and not cond():
            time.sleep(0.05)

    def test_an_opener_that_fails_is_said_by_its_exit_status(self):
        self.opener('echo "gio: no application" >&2\nexit 4\n')
        p = self.dir / "AGENTS.md"
        p.write_text("x")
        self.assertTrue(self.sc.open_link(str(p)))
        self.wait_for(lambda: self.failed)
        self.assertEqual(len(self.failed), 1, self.failed)
        target, why = self.failed[0]
        self.assertEqual(target, str(p))
        self.assertIn("exit 4", why)
        self.assertIn("failed", why)
        self.assertNotIn("gio", why)

    def test_the_opener_s_stderr_is_nobody_s_pipe(self):
        seen = self.dir / "fd2.txt"
        self.opener(f'readlink /proc/self/fd/2 > "{seen}"\n')
        p = self.dir / "a.md"
        p.write_text("x")
        self.sc.open_link(str(p))
        self.wait_for(lambda: seen.exists() and seen.read_text())
        self.assertEqual(seen.read_text().strip(), "/dev/null")

    def test_what_it_opened_outlives_this_program(self):
        # The acceptance test for the finding: an opener still running
        # when this program has gone writes to its stderr and carries
        # on.
        done = self.dir / "done"
        self.opener(f'sleep 1\necho late >&2\ntouch "{done}"\n')
        p = self.dir / "a.md"
        p.write_text("x")
        src = str(Path(__file__).resolve().parents[1] / "src")
        code = (
            f"import sys; sys.path.insert(0, {src!r});"
            "from yvsai.ui import opener;"
            f"opener.launch({str(p)!r});"
            "import time; time.sleep(0.3)"
        )
        import subprocess
        import sys

        subprocess.run([sys.executable, "-c", code], timeout=30, check=True)
        self.wait_for(done.exists, secs=6.0)
        self.assertTrue(done.exists(), "the opener died after its parent")

    def test_a_relative_target_goes_over_absolute(self):
        # A file the model named `--manual` is a file, never an option.
        seen = self.dir / "argv.txt"
        self.opener(f'printf "%s" "$1" > "{seen}"\n')
        here = os.getcwd()
        self.addCleanup(os.chdir, here)
        os.chdir(self.dir)
        (self.dir / "--manual").write_text("x")
        self.assertTrue(self.sc.open_link("--manual"))
        self.wait_for(lambda: seen.exists() and seen.read_text())
        self.assertEqual(seen.read_text(), str(self.dir / "--manual"))

    def test_this_session_s_names_stay_behind(self):
        # As the shell pane drops them: an application a click starts
        # passes them on, and a `yvsai` it runs would resolve this
        # conversation's folder.
        seen = self.dir / "env.txt"
        self.opener(f'env > "{seen}"\n')
        os.environ["YVSAI_SESSION"] = "0123"
        os.environ["YVSAI_SCOPE"] = "proj"
        os.environ["YVSAI_HOME"] = str(self.dir / "h")
        p = self.dir / "a.md"
        p.write_text("x")
        self.sc.open_link(str(p))
        self.wait_for(lambda: seen.exists() and seen.read_text())
        names = {ln.split("=", 1)[0] for ln in seen.read_text().splitlines()}
        # Asked by name: a failure must not print the environment.
        self.assertFalse("YVSAI_SESSION" in names, "YVSAI_SESSION went")
        self.assertFalse("YVSAI_SCOPE" in names, "YVSAI_SCOPE went")
        self.assertTrue("YVSAI_HOME" in names, "YVSAI_HOME was dropped")

    def test_one_that_succeeds_says_nothing(self):
        self.opener("exit 0\n")
        p = self.dir / "a.md"
        p.write_text("x")
        self.assertTrue(self.sc.open_link(str(p)))
        time.sleep(0.5)
        self.assertEqual(self.failed, [])

    def test_the_snap_terminal_environment_is_put_back_for_the_opener(self):
        seen = self.dir / "env.txt"
        self.opener(f'env > "{seen}"\n')
        os.environ["GTK_PATH"] = "/snap/code/261/usr/lib/gtk-3.0"
        os.environ["GTK_PATH_VSCODE_SNAP_ORIG"] = ""
        os.environ["XDG_DATA_HOME"] = "/home/u/snap/code/261/.local/share"
        os.environ["XDG_DATA_HOME_VSCODE_SNAP_ORIG"] = "/home/u/.local/share"
        p = self.dir / "a.md"
        p.write_text("x")
        self.sc.open_link(str(p))
        self.wait_for(lambda: seen.exists() and seen.read_text())
        env = dict(
            ln.split("=", 1)
            for ln in seen.read_text().splitlines()
            if "=" in ln
        )
        # Asked by name: a failure must not print the environment.
        self.assertFalse("GTK_PATH" in env, "GTK_PATH reached the opener")
        self.assertEqual(env.get("XDG_DATA_HOME"), "/home/u/.local/share")
        self.assertFalse("XDG_DATA_HOME_VSCODE_SNAP_ORIG" in env)

    def test_a_path_that_does_not_exist_is_not_handed_over(self):
        self.opener("exit 0\n")
        self.assertFalse(self.sc.open_link(str(self.dir / "nope.md")))
        self.assertFalse(self.sc.open_link("javascript:alert(1)"))


if __name__ == "__main__":
    unittest.main()
