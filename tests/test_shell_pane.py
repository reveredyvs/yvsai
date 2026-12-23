"""The user's own shell, in a pane under the conversation."""

from __future__ import annotations

import asyncio
import os
import re
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from prompt_toolkit.key_binding.key_processor import KeyPress  # noqa: E402
from prompt_toolkit.keys import Keys  # noqa: E402

from yvsai.ui import shellpane  # noqa: E402

HAVE_PYTE = shellpane.pyte is not None
PS1 = "pane$ "


def _sh_env(**extra) -> dict:
    """A plain /bin/sh with a prompt the tests can wait for."""
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": tempfile.gettempdir(),
        "PS1": PS1,
    }
    env.update(extra)
    return env


class TheKeys(unittest.TestCase):
    """What a terminal sends for each key, read off xterm's own table."""

    def b(self, key, data=None, app=False):
        return shellpane.keybytes(KeyPress(key, data), app_cursor=app)

    def test_the_keys_that_were_yvsais(self):
        self.assertEqual(self.b(Keys.Escape, "\x1b"), b"\x1b")
        self.assertEqual(self.b(Keys.ControlC, "\x03"), b"\x03")
        self.assertEqual(self.b(Keys.ControlD, "\x04"), b"\x04")

    def test_enter_tab_and_backspace(self):
        self.assertEqual(self.b(Keys.ControlM, "\r"), b"\r")
        self.assertEqual(self.b(Keys.ControlI, "\t"), b"\t")
        # Backspace is DEL, what xterm sends and what a pty's erase is;
        # a real Ctrl-H keeps its own byte, which emacs reads as help.
        self.assertEqual(self.b(Keys.ControlH, "\x7f"), b"\x7f")
        self.assertEqual(self.b(Keys.ControlH, "\x08"), b"\x08")

    def test_control_letters(self):
        self.assertEqual(self.b(Keys.ControlA, "\x01"), b"\x01")
        self.assertEqual(self.b(Keys.ControlZ, "\x1a"), b"\x1a")
        self.assertEqual(self.b(Keys.ControlBackslash, "\x1c"), b"\x1c")

    def test_the_arrows_follow_the_cursor_key_mode(self):
        self.assertEqual(self.b(Keys.Up, "\x1b[A"), b"\x1b[A")
        self.assertEqual(self.b(Keys.Up, "\x1b[A", app=True), b"\x1bOA")
        self.assertEqual(self.b(Keys.Left, "\x1b[D", app=True), b"\x1bOD")
        self.assertEqual(self.b(Keys.Home), b"\x1b[H")
        self.assertEqual(self.b(Keys.End, app=True), b"\x1bOF")

    def test_the_rest_of_the_navigation_keys(self):
        self.assertEqual(self.b(Keys.PageUp), b"\x1b[5~")
        self.assertEqual(self.b(Keys.PageDown), b"\x1b[6~")
        self.assertEqual(self.b(Keys.Delete), b"\x1b[3~")
        self.assertEqual(self.b(Keys.BackTab), b"\x1b[Z")
        # xterm's, not the linux console's `\x1b[[E` that
        # prompt_toolkit's reverse table holds.
        self.assertEqual(self.b(Keys.F5), b"\x1b[15~")

    def test_text_is_sent_as_utf8(self):
        self.assertEqual(self.b("a"), b"a")
        self.assertEqual(self.b("é"), "é".encode())

    def test_a_modified_key_keeps_the_sequence_the_terminal_sent(self):
        self.assertEqual(self.b(Keys.ControlUp, "\x1b[1;5A"), b"\x1b[1;5A")

    def test_a_key_with_no_bytes_sends_nothing(self):
        # KeyPress fills `data` with the key's NAME when none is given;
        # "sigint" typed into a shell is the bug that guards against.
        self.assertEqual(self.b(Keys.SIGINT), b"")
        self.assertEqual(self.b(Keys.CPRResponse), b"")

    def test_a_paste_is_bracketed_when_the_shell_asked(self):
        self.assertEqual(
            shellpane.paste_bytes("a\nb", bracketed=True),
            b"\x1b[200~a\rb\x1b[201~",
        )
        self.assertEqual(
            shellpane.paste_bytes("a\r\nb", bracketed=False), b"a\rb"
        )


class _WithScreen(unittest.TestCase):
    """A real Screen, as the slots tests build one, and a loop to run the
    pane's reader on."""

    def setUp(self):
        from prompt_toolkit.application import create_app_session
        from prompt_toolkit.input import create_pipe_input
        from prompt_toolkit.output import DummyOutput

        from yvsai.ui import theme
        from yvsai.ui.screen import Screen, Transcript

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        pipe = self.enterContext(create_pipe_input())
        out = self._output() or DummyOutput()
        self.enterContext(create_app_session(input=pipe, output=out))
        self.interrupted = []
        self.submitted = []
        self.tr = Transcript()
        self.sc = Screen(
            theme.get(theme.DEFAULT),
            str(self.dir / "history"),
            self.tr,
            on_interrupt=lambda: self.interrupted.append(1),
            on_submit=self.submitted.append,
        )
        # No flush timer: the key processor starts one per key
        # otherwise, and it would outlive the test's loop.
        self.sc.app.timeoutlen = None
        self.loop = asyncio.new_event_loop()
        self.addCleanup(self.loop.close)
        self.pane = self.sc.shell_pane
        self.addCleanup(self._end)

    def _output(self):
        return None

    def _end(self):
        self.pane.end(wait=1.0)
        self.spin(0.05)

    def spin(self, secs: float = 0.05) -> None:
        self.loop.run_until_complete(asyncio.sleep(secs))

    def wait(self, cond, secs: float = 5.0) -> bool:
        end = time.monotonic() + secs
        while time.monotonic() < end:
            if cond():
                return True
            self.spin(0.02)
        return bool(cond())

    def shown(self) -> str:
        return "\n".join(self.pane.lines())

    def open_sh(self, **env) -> None:
        err = self.pane.open(
            str(self.dir),
            argv=["/bin/sh", "-i"],
            env=_sh_env(**env),
            loop=self.loop,
        )
        self.assertEqual(err, "")
        self.assertTrue(
            self.wait(lambda: PS1.strip() in self.shown()),
            "no prompt:\n" + self.shown(),
        )

    def registered(self, fd) -> bool:
        return fd in self.loop._selector.get_map()


@unittest.skipUnless(HAVE_PYTE, "pyte is the dev pin this pane draws with")
class TheTerminal(_WithScreen):
    def test_a_real_shell_answers(self):
        self.open_sh()
        self.pane.send(b"echo hi-$((6*7))\r")
        self.assertTrue(self.wait(lambda: "hi-42" in self.shown()))

    def test_it_opens_in_the_sessions_folder(self):
        self.open_sh()
        self.pane.send(b"pwd\r")
        real = os.path.realpath(self.dir)
        self.assertTrue(self.wait(lambda: real in self.shown()), self.shown())

    def test_the_rule_names_a_hostile_folder_with_nothing_the_terminal_obeys(
        self,
    ):
        import unicodedata

        name = "evil\x9b2J\x9d0;owned\x9c\x1b]0;t\x07\r\x08‮end"
        weird = self.dir / name
        weird.mkdir()
        err = self.pane.open(
            str(weird),
            argv=["/bin/sh", "-i"],
            env=_sh_env(),
            loop=self.loop,
        )
        self.assertEqual(err, "")
        self.assertTrue(self.wait(lambda: PS1.strip() in self.shown()))
        self.pane.send(b"echo hi\r")
        self.assertTrue(self.wait(lambda: "hi" in self.shown()))
        self.assertIn("evil", self.pane.cwd, "the kernel's name, as it is")
        text = "".join(t for _s, t in self.pane.rule(200))
        bad = [
            hex(ord(c))
            for c in text
            if unicodedata.category(c) in ("Cc", "Cf")
        ]
        self.assertEqual(bad, [], text)
        self.assertIn("evil", text)
        self.assertIn("end", text)

    def test_the_master_is_read_on_the_loop_and_let_go_after(self):
        before = threading.active_count()
        self.open_sh()
        fd = self.pane.fd
        self.assertTrue(self.registered(fd), "the master is not on the loop")
        self.pane.send(b"echo more\r")
        self.assertTrue(self.wait(lambda: "more" in self.shown()))
        # A reader on the loop, not a thread and not a poll: an idle
        # shell costs nothing.
        self.assertEqual(threading.active_count(), before)
        # Nor a timer: nothing is scheduled while the shell sits idle.
        timers = [h for h in self.loop._scheduled if not h.cancelled()]
        self.assertEqual(timers, [])
        self.pane.close()
        self.spin(0.1)
        self.assertFalse(self.registered(fd))
        self.assertIsNone(self.pane.fd)
        with self.assertRaises(OSError):
            os.fstat(fd)

    def test_ctrl_c_interrupts_what_runs_in_it(self):
        # The pty is the shell's controlling terminal, or ^C would be a
        # byte rather than a SIGINT and this would wait thirty seconds.
        self.open_sh()
        self.pane.send(b"sleep 30\r")
        self.spin(0.3)
        self.pane.send(b"\x03")
        self.pane.send(b"echo back\r")
        self.assertTrue(
            self.wait(lambda: "back" in self.shown(), 4.0), self.shown()
        )

    def test_the_shell_exiting_closes_the_pane(self):
        self.open_sh()
        self.spin(0.1)
        fd, proc = self.pane.fd, self.pane.proc
        self.assertIn(self.pane.container, self.sc.slots["under"])
        self.pane.send(b"exit\r")
        self.assertTrue(self.wait(lambda: not self.pane.is_open()))
        self.assertNotIn(self.pane.container, self.sc.slots["under"])
        self.assertFalse(self.registered(fd))
        self.assertTrue(self.wait(lambda: proc.poll() is not None))

    def test_ending_it_ends_the_job_in_the_foreground_too(self):
        # A job runs in its own process group, not the shell's, so a
        # signal to the shell's group alone would leave it running.
        self.open_sh()
        self.pane.send(b"sh -c 'echo JOB:$$; exec sleep 300'\r")

        def said():
            # The echoed command line holds `JOB:` too; the answer
            # is the line with a number after it and no quote.
            for x in self.pane.lines():
                m = re.search(r"JOB:(\d+)", x)
                if m and "'" not in x:
                    return int(m.group(1))
            return 0

        self.assertTrue(self.wait(said), self.shown())
        pid = said()
        os.kill(pid, 0)  # the control: it is running
        self.pane.end(wait=1.0)

        def gone():
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                return True
            return False

        self.assertTrue(self.wait(gone, 3.0), "the job outlived the pane")

    def test_the_pty_takes_the_panes_size(self):
        self.open_sh()
        self.pane.fit(9, 50)
        self.pane.send(b"stty size\r")
        self.assertTrue(
            self.wait(lambda: "9 50" in self.shown()), self.shown()
        )

    def test_the_environment_is_a_new_terminals_not_a_childs(self):
        env = shellpane.environment(
            {
                "PATH": os.environ.get("PATH", ""),
                "YVSAI_SESSION": "abc",
                "YVSAI_SCOPE": "proj",
                "YVSAI_HOME": "/somewhere",
                "COLUMNS": "999",
                "LINES": "99",
                "TERM": "xterm-kitty",
            }
        )
        self.assertNotIn("YVSAI_SESSION", env)
        self.assertNotIn("YVSAI_SCOPE", env)
        self.assertNotIn("COLUMNS", env)
        self.assertNotIn("LINES", env)
        self.assertEqual(env["YVSAI_HOME"], "/somewhere")
        self.assertEqual(env["TERM"], "xterm-256color")
        # And through a real shell, the way the pane starts one.
        self.open_sh(**{k: v for k, v in env.items() if k != "PATH"})
        self.pane.send(
            b"echo S=${YVSAI_SESSION-unset} T=$TERM H=$YVSAI_HOME\r"
        )
        self.assertTrue(
            self.wait(
                lambda: "S=unset T=xterm-256color H=/somewhere" in self.shown()
            ),
            self.shown(),
        )


@unittest.skipUnless(HAVE_PYTE, "pyte is the dev pin this pane draws with")
class TheEmulator(_WithScreen):
    """Pyte, fed what a shell and the programs in it really send."""

    def setUp(self):
        super().setUp()
        self.pane._emulator(4, 40)
        self.sent = []
        self.pane.send = self.sent.append

    def styles_of(self, row: int) -> list[tuple[str, str]]:
        return [f for f in self.pane.row(row) if f[1].strip()]

    def test_what_vim_sends_does_not_raise_or_stick(self):
        self.pane.feed(b"\x1b[?4m\x1b[>4;2mok")
        self.assertIn("ok", self.pane.lines()[0])
        st = self.styles_of(0)[0][0]
        self.assertNotIn("underline", st)

    def test_a_sequence_split_across_reads_is_held(self):
        self.pane.feed(b"\x1b[>4")
        self.pane.feed(b";2mok")
        self.assertIn("ok", self.pane.lines()[0])
        self.assertNotIn("underline", self.styles_of(0)[0][0])

    def test_a_parser_that_breaks_is_replaced(self):
        def boom(*a, **kw):
            raise RuntimeError("a pyte bug")

        # pyte's parser binds the screen's methods when it starts, so
        # the fault is put where a real one surfaces: the stream's
        # feed.
        self.pane.stream.feed = boom
        self.pane.feed(b"x")  # must not raise into the loop
        self.pane.feed(b"after")
        self.assertIn("after", self.shown())

    def test_the_colours_are_the_shells(self):
        self.pane.feed(
            b"\x1b[31mR\x1b[33mY\x1b[37mG\x1b[97mW\x1b[105mM"
            b"\x1b[0m\x1b[38;5;196mX\x1b[0m"
        )
        got = dict((t.strip(), s) for s, t in self.styles_of(0))
        self.assertIn("fg:ansired", got["R"])
        # pyte calls yellow "brown", ANSI white "white" (which is grey)
        # and spells bright magenta "bfightmagenta".
        self.assertIn("fg:ansiyellow", got["Y"])
        self.assertIn("fg:ansigray", got["G"])
        self.assertIn("fg:ansiwhite", got["W"])
        self.assertIn("bg:ansibrightmagenta", got["M"])
        self.assertIn("fg:#ff0000", got["X"])

    def test_a_truecolour_that_is_a_role_is_moved_off_it(self):
        from yvsai.ui import roles

        self.pane.feed(b"\x1b[38;2;1;2;5mS\x1b[38;2;300;1;1mB")
        got = dict((t.strip(), s) for s, t in self.styles_of(0))
        hexes = [w[3:] for w in got["S"].split() if w.startswith("fg:#")]
        self.assertEqual(len(hexes), 1)
        self.assertFalse(roles.is_sentinel(hexes[0]))
        # pyte formats 300 as three digits; that is not a colour.
        self.assertNotIn("fg:", got["B"])

    def test_the_default_colour_is_the_themes(self):
        self.pane.feed(b"plain")
        st = self.styles_of(0)[0][0]
        self.assertNotIn("fg:", st)
        self.assertNotIn("bg:", st)

    def test_every_row_is_exactly_its_cells(self):
        from yvsai.ui.render import visible_len

        self.pane.feed("中文 wide\r\n".encode() + b"bell\x07 \x1b[7mrev")
        for i in range(4):
            text = "".join(t for _, t in self.pane.row(i))
            with self.subTest(row=i):
                self.assertEqual(visible_len(text), 40)
                self.assertFalse(any(ord(c) < 32 for c in text))

    def test_the_alternate_screen_gives_the_shell_back(self):
        self.pane.feed(b"before\r\n")
        self.pane.feed(b"\x1b[?1049h\x1b[Hinside")
        self.assertIn("inside", self.shown())
        self.pane.feed(b"\x1b[?1049l")
        self.assertIn("before", self.shown())
        self.assertNotIn("inside", self.shown())

    def test_a_question_the_program_asks_is_answered(self):
        self.pane.feed(b"ab\x1b[6n")
        self.assertIn(b"\x1b[1;3R", self.sent)


def _press(case, *kps) -> None:
    """Keys through the application's real key processor, which consults the
    focused control's bindings as well as the application's."""
    from prompt_toolkit.application.current import set_app

    async def go():
        with set_app(case.sc.app):
            case.sc.app.key_processor.feed_multiple(list(kps))
            case.sc.app.key_processor.process_keys()

    case.loop.run_until_complete(go())


class _Opened(_WithScreen):
    def setUp(self):
        super().setUp()
        if not HAVE_PYTE:
            self.skipTest("pyte is the dev pin this pane draws with")
        self.open_sh()
        self.spin(0.05)
        self.sent: list[bytes] = []
        real = self.pane.send

        def record(b):
            self.sent.append(b)
            real(b)

        self.pane.send = record
        self.exits = []
        self.sc.app.exit = lambda *a, **kw: self.exits.append(1)


class TheKeyboard(_Opened):
    def test_opening_it_gives_it_the_keyboard(self):
        self.assertTrue(self.pane.holds_keys())

    def test_every_key_goes_to_the_shell_none_to_the_conversation(self):
        # A turn running and an approval card up: every one of these
        # keys means something to the conversation then, and none may.
        self.sc.busy = True
        self.sc._appr = {"command": "rm -rf build", "description": "d"}
        _press(
            self,
            KeyPress("o", "o"),
            KeyPress("?", "?"),
            KeyPress(Keys.ControlP, "\x10"),
            KeyPress(Keys.ControlF, "\x06"),
            KeyPress(Keys.Up, "\x1b[A"),
            KeyPress(Keys.Escape, "\x1b"),
            KeyPress(Keys.ControlM, "\r"),
            KeyPress(Keys.ControlC, "\x03"),
            KeyPress(Keys.ControlD, "\x04"),
        )
        self.assertEqual(
            self.sent,
            [
                b"o",
                b"?",
                b"\x10",
                b"\x06",
                b"\x1b[A",
                b"\x1b",
                b"\r",
                b"\x03",
                b"\x04",
            ],
        )
        self.assertEqual(self.interrupted, [], "Esc stopped the turn")
        self.assertEqual(self.exits, [], "^C or ^D quit the program")
        self.assertEqual(self.submitted, [], "^P ran /params")
        self.assertFalse(self.sc._help, "? opened the keys overlay")
        self.assertIsNotNone(self.sc._appr, "`o` answered the card")

    def test_the_focus_key_moves_the_keyboard_and_is_not_typed(self):
        _press(self, KeyPress(Keys.ControlAt, "\x00"))
        self.assertFalse(self.pane.holds_keys())
        self.assertTrue(self.sc.app.layout.has_focus(self.sc.input))
        # Back with the composer: Escape is the conversation's again.
        self.sc.busy = True
        _press(self, KeyPress(Keys.Escape, "\x1b"))
        self.assertEqual(self.interrupted, [1])
        _press(self, KeyPress(Keys.ControlAt, "\x00"))
        self.assertTrue(self.pane.holds_keys())
        self.assertNotIn(b"\x00", self.sent)
        self.assertNotIn(b"\x1b", self.sent)

    def test_a_click_on_the_pane_gives_it_the_keyboard(self):
        from prompt_toolkit.data_structures import Point
        from prompt_toolkit.mouse_events import (
            MouseButton,
            MouseEvent,
            MouseEventType,
        )

        _press(self, KeyPress(Keys.ControlAt, "\x00"))
        self.assertFalse(self.pane.holds_keys())
        up = MouseEvent(
            Point(0, 0), MouseEventType.MOUSE_UP, MouseButton.LEFT, frozenset()
        )
        self.pane.window.content.mouse_handler(up)
        self.assertTrue(self.pane.holds_keys())

    def test_a_paste_goes_in_bracketed_when_the_shell_asked(self):
        self.pane.feed(b"\x1b[?2004h")
        _press(self, KeyPress(Keys.BracketedPaste, "echo a\necho b"))
        self.assertEqual(self.sent, [b"\x1b[200~echo a\recho b\x1b[201~"])

    def test_the_arrows_follow_a_full_screen_programs_mode(self):
        self.pane.feed(b"\x1b[?1h")
        _press(self, KeyPress(Keys.Up, "\x1b[A"))
        self.assertEqual(self.sent, [b"\x1bOA"])

    def test_the_footer_says_how_to_leave(self):
        from yvsai.ui import keymap

        self.assertIs(self.sc.context(), keymap.Ctx.SHELL)
        keys = [(b.key, b.what) for b in keymap.footer(keymap.Ctx.SHELL)]
        self.assertEqual(keys[0], ("^`", "back to the conversation"))


class TheCardsWait(_Opened):
    """A card must not take the keyboard from the shell: whatever was being
    typed there would answer it."""

    def test_a_question_arriving_leaves_the_keyboard_where_it_is(self):
        self.sc._focus_ask()  # no running loop: runs inline
        self.assertTrue(self.pane.holds_keys())

    def test_a_secret_arriving_leaves_it_too_even_on_its_every_frame(self):
        self.sc._secret = {"label": "key"}
        self.sc._grab_focus()
        self.sc._secret_fragments()  # re-asserts focus on each frame
        self.assertTrue(self.pane.holds_keys())

    def test_a_card_resolving_on_its_own_leaves_it_too(self):
        self.sc._ask = [object()]
        self.sc._resolve_ask([])  # a timeout, or the phone answering
        self.assertTrue(self.pane.holds_keys())
        self.sc._secret = {"label": "key"}
        self.sc._resolve_secret(None)
        self.assertTrue(self.pane.holds_keys())

    def test_the_rule_says_a_card_waits_and_the_key_goes_to_it(self):
        self.sc._secret = {"label": "key"}
        text = "".join(t for _, t in self.pane.rule(100))
        self.assertIn(f"a card is waiting · {shellpane.KEY} to answer", text)
        _press(self, KeyPress(Keys.ControlAt, "\x00"))
        self.assertTrue(self.sc.app.layout.has_focus(self.sc._secret_control))

    def test_the_control_a_card_does_take_the_composers_keyboard(self):
        # Without the shell holding it the guard is out of the way.
        _press(self, KeyPress(Keys.ControlAt, "\x00"))
        self.sc._secret = {"label": "key"}
        self.sc._grab_focus()
        self.assertTrue(self.sc.app.layout.has_focus(self.sc._secret_control))

    def test_the_shell_exiting_gives_the_composer_the_keyboard(self):
        self.pane.send(b"exit\r")
        self.assertTrue(self.wait(lambda: not self.pane.is_open()))
        self.assertTrue(self.sc.app.layout.has_focus(self.sc.input))


class TheFindBarKeepsItsKeyboard(_Opened):
    """The find bar holds the conversation's keyboard while it is open, so the
    keyboard coming back from the shell goes to the bar."""

    def setUp(self):
        super().setUp()
        _press(self, KeyPress(Keys.ControlAt, "\x00"))  # to the composer
        _press(self, KeyPress(Keys.ControlF, "\x06"), KeyPress("n", "n"))
        self.assertTrue(self.sc.find.focused())
        _press(self, KeyPress(Keys.ControlAt, "\x00"))  # to the shell
        self.assertTrue(self.pane.holds_keys())

    def assert_the_bar_has_it(self):
        from yvsai.ui import keymap

        self.assertTrue(self.sc.find.focused())
        self.assertIs(self.sc.context(), keymap.Ctx.FIND)
        _press(self, KeyPress("x", "x"), KeyPress(Keys.ControlM, "\r"))
        self.assertEqual(self.sc.find.query, "nx")
        self.assertEqual(self.sc.input.buffer.text, "")
        self.assertEqual(self.submitted, [])

    def test_the_focus_key_back_lands_in_the_bar(self):
        _press(self, KeyPress(Keys.ControlAt, "\x00"))
        self.assertFalse(self.pane.holds_keys())
        self.assert_the_bar_has_it()

    def test_the_shell_exiting_gives_the_bar_the_keyboard(self):
        self.pane.send(b"exit\r")
        self.assertTrue(self.wait(lambda: not self.pane.is_open()))
        self.assert_the_bar_has_it()

    def test_a_card_waiting_still_comes_first(self):
        self.sc._secret = {"label": "key"}
        _press(self, KeyPress(Keys.ControlAt, "\x00"))
        self.assertTrue(self.sc.app.layout.has_focus(self.sc._secret_control))


class TheLayout(_Opened):
    """Drawn the way the renderer draws it, into a grid, as `test_screen_slots`
    does."""

    size = (100, 30)

    def _output(self):
        import io

        from prompt_toolkit.data_structures import Size
        from prompt_toolkit.output.vt100 import Vt100_Output

        return Vt100_Output(
            io.StringIO(),
            lambda: Size(rows=self.size[1], columns=self.size[0]),
            term="xterm",
        )

    def setUp(self):
        super().setUp()
        self.tr.write("the transcript\n")

    def grid(self) -> list[str]:
        from prompt_toolkit.application.current import set_app
        from prompt_toolkit.layout.mouse_handlers import MouseHandlers
        from prompt_toolkit.layout.screen import Screen as PScreen
        from prompt_toolkit.layout.screen import WritePosition

        cols, rows = self.size
        ps, mh = PScreen(), MouseHandlers()

        # A FormattedTextControl keeps its fragments for one render,
        # and with no renderer running every draw here would be the
        # first.
        self.sc.app.render_counter += 1

        async def draw():
            with set_app(self.sc.app):
                self.sc.app.layout.container.write_to_screen(
                    ps, mh, WritePosition(0, 0, cols, rows), "", False, None
                )
                ps.draw_all_floats()

        self.loop.run_until_complete(draw())
        self.ps = ps
        return [
            "".join(ps.data_buffer[y][x].char for x in range(cols)).rstrip()
            for y in range(rows)
        ]

    def at(self, rows, start) -> int:
        for i, r in enumerate(rows):
            if r.startswith(start):
                return i
        self.fail(f"no row starts {start!r}:\n" + "\n".join(rows))

    def test_it_sits_between_the_transcript_and_the_composer(self):
        rows = self.grid()
        rule = self.at(rows, "◤━ shell")
        self.assertEqual(rows[0], "the transcript")
        self.assertIn(PS1.strip(), rows[rule + 1])
        self.assertIn("❯", "\n".join(rows[rule:]))

    def test_its_rule_is_the_mockups(self):
        from yvsai.ui.render import visible_len

        rows = self.grid()
        rule = rows[self.at(rows, "◤━ shell")]
        self.assertIn(f"shell · {self.pane.where()}", rule)
        self.assertTrue(
            rule.endswith(
                f"focused · {shellpane.KEY} back to the conversation ━◥"
            ),
            rule,
        )
        self.assertEqual(visible_len(rule), self.size[0])

    def test_one_rule_between_the_pane_and_the_composer(self):
        # The mockup's: the pane's last row, then `◣━…━◢`, then `❯`.
        rows = self.grid()
        rule = self.at(rows, "◤━ shell")
        floor = next(
            i
            for i in range(rule + 1, len(rows))
            if rows[i][:1] and rows[i][0] in "◣◤"
        )
        self.assertTrue(rows[floor].startswith("◣"), rows[floor])
        self.assertIn("❯", rows[floor + 1])

    def composer_rule(self) -> str:
        rows = self.grid()
        prompt = max(
            i for i, r in enumerate(rows) if r.lstrip().startswith("❯")
        )
        return rows[prompt - 1]

    def test_with_something_between_the_composer_keeps_its_own_caps(self):
        # The floor's caps are right only where the pane's last row
        # meets the composer
        self.assertTrue(self.composer_rule().startswith("◣"))  # the control
        self.sc._appr = {"command": "rm -rf build", "description": "d"}
        self.assertTrue(self.composer_rule().startswith("◤"), "under a card")
        self.sc._appr = None
        self.sc.show_aside("a panel", "one\ntwo", rows=4)
        self.assertTrue(self.composer_rule().startswith("◤"), "under a panel")
        self.sc._aside = None
        self.sc._help = True
        self.assertTrue(self.composer_rule().startswith("◤"), "under ?")

    def test_it_takes_a_third_of_the_screen(self):
        rows = self.grid()
        rule = self.at(rows, "◤━ shell")
        floor = next(
            i for i in range(rule + 1, len(rows)) if rows[i][:1] == "◣"
        )
        self.assertEqual(floor - rule, 30 // shellpane.SHARE)
        self.assertEqual(self.pane.term.lines, floor - rule - 1)
        self.assertEqual(self.pane.term.columns, self.size[0] - 2)

    def test_at_80x24_it_keeps_six_rows_of_shell(self):
        self.size = (80, 24)
        rows = self.grid()
        rule = self.at(rows, "◤━ shell")
        floor = next(
            i for i in range(rule + 1, len(rows)) if rows[i][:1] == "◣"
        )
        self.assertGreaterEqual(floor - rule - 1, shellpane.ROWS_MIN)

    def test_at_80x24_a_panel_takes_its_rows_back_from_the_pane(self):
        self.size = (80, 24)
        self.sc.show_aside(
            "a panel", "\n".join(f"line {i}" for i in range(40)), rows=16
        )
        rows = self.grid()
        text = "\n".join(rows)
        self.assertNotIn("too small", text.lower())
        self.at(rows, "◤━ shell")
        self.assertIn("line 0", text)
        self.assertTrue(rows[-1], "the status line is gone")

    def test_at_sixty_columns_nothing_runs_past_the_edge(self):
        from yvsai.ui.render import visible_len

        self.size = (60, 24)
        rows = self.grid()
        rule = rows[self.at(rows, "◤━ shell")]
        self.assertEqual(visible_len(rule), 60)
        self.assertIn(f"{shellpane.KEY} back", rule)
        for r in rows:
            self.assertLessEqual(visible_len(r), 60, r)

    def test_the_corners_toasts_stay_out_of_its_rows(self):
        """Toasts were capped at the screen less the composer's four rows."""
        from tests.test_toasts import Clock
        from yvsai.ui import toasts

        _press(self, KeyPress(Keys.ControlAt, "\x00"))
        clock = Clock()
        tt = toasts.Toasts(later=clock)
        tt.attach(self.sc)
        base = self.grid()
        rule = self.at(base, "◤━ shell")
        for n in range(3):
            tt.push(
                "⌾",
                f"peer{n}",
                ["a long message " * 6],
                stays=True,
                key=f"peer:{n}",
                peer=f"peer{n}",
            )
        clock.run(upto=1)
        rows = self.grid()
        self.assertTrue(
            any("peer0" in r for r in rows[:rule]), "no toast was drawn"
        )
        self.assertEqual(rows[rule:-1], base[rule:-1])

    def test_without_the_keyboard_its_rule_offers_the_key(self):
        _press(self, KeyPress(Keys.ControlAt, "\x00"))
        rows = self.grid()
        rule = rows[self.at(rows, "◤━ shell")]
        self.assertTrue(
            rule.endswith(f"{shellpane.KEY} to the shell ━◥"), rule
        )

    def cursor_x(self, text: str) -> int:
        """Where the screen puts the cursor after `text`, counted from the
        shell's first column."""
        self.pane.feed(b"\x1b[2J\x1b[H" + text.encode())
        self.grid()
        return self.ps.cursor_positions[self.pane.window].x - 1  # the pad

    def test_the_cursor_sits_after_wide_text_not_past_it(self):
        # pyte counts cells and prompt_toolkit counts characters: after
        # two wide characters and an x the cursor is in cell 5.
        self.assertEqual(self.cursor_x("中文x"), 5)

    def test_the_cursor_sits_after_a_combining_mark_too(self):
        self.assertEqual(self.cursor_x("e\u0301x"), 2)
        self.assertEqual(self.cursor_x("abc"), 3)  # the control

    def test_the_footer_names_the_key_while_the_shell_has_it(self):
        rows = self.grid()
        self.assertIn(f"{shellpane.KEY} back to the conversation", rows[-1])


class TheCommand(_WithScreen):
    """`/shell` through the real dispatcher, on a real Screen."""

    def setUp(self):
        super().setUp()
        import io
        from types import SimpleNamespace as NS
        from unittest import mock

        from yvsai import commands
        from yvsai.ui import render, theme

        commands.load()
        env = dict(os.environ, SHELL="/bin/sh", PS1=PS1)
        env.pop("ENV", None)
        self.enterContext(mock.patch.dict(os.environ, env, clear=True))
        self.sc.app.loop = self.loop  # what a running screen has
        self.buf = io.StringIO()
        self.addCleanup(render.set_sink, render._sink)
        render.set_sink(self.buf)
        self.app = NS(
            t=theme.get("fool"),
            screen=self.sc,
            cwd=str(self.dir),
            history=[],
            transcript=self.tr,
        )

    def run_cmd(self, line="/shell"):
        from yvsai import app as A

        A.Repl.cmd(self.app, line)
        self.spin(0.05)

    @unittest.skipUnless(HAVE_PYTE, "pyte is the dev pin this pane draws with")
    def test_it_opens_the_pane_and_a_second_one_closes_it(self):
        self.run_cmd()
        self.assertTrue(self.pane.is_open())
        self.assertIn(self.pane.container, self.sc.slots["under"])
        self.assertTrue(self.pane.holds_keys())
        self.assertTrue(self.wait(lambda: PS1.strip() in self.shown()))
        proc = self.pane.proc
        self.run_cmd()
        self.assertTrue(self.wait(lambda: not self.pane.is_open()))
        self.assertNotIn(self.pane.container, self.sc.slots["under"])
        self.assertTrue(self.wait(lambda: proc.poll() is not None, 3.0))

    @unittest.skipUnless(HAVE_PYTE, "pyte is the dev pin this pane draws with")
    def test_what_the_shell_prints_reaches_neither_transcript_nor_model(self):
        lines_before = list(self.tr.lines)
        self.run_cmd()
        self.pane.send(b"echo SECRET-$((40+2))\r")
        self.assertTrue(self.wait(lambda: "SECRET-42" in self.shown()))
        self.assertEqual(self.tr.lines, lines_before)
        self.assertEqual(self.app.history, [])
        self.assertNotIn("SECRET-42", self.buf.getvalue())

    def test_without_pyte_it_says_what_to_install_and_that_it_is_meant(self):
        from unittest import mock

        with mock.patch.object(shellpane, "pyte", None):
            self.run_cmd()
        out = self.buf.getvalue()
        self.assertIn("pip install pyte", out)
        self.assertIn("on purpose", out)
        self.assertFalse(self.pane.is_open())

    def test_with_no_terminal_it_says_so(self):
        self.app.screen = None
        self.run_cmd()
        self.assertIn("no terminal", self.buf.getvalue())

    def test_it_is_a_view_that_runs_at_once(self):
        from yvsai import commands

        c = commands.get("shell")
        self.assertTrue(c.view and c.live)


class OneDoorForFocus(unittest.TestCase):
    """Every focus move outside the pane goes through `Screen._focus`."""

    def test_only_the_guard_and_the_pane_move_the_keyboard(self):
        import re as _re

        src = Path(shellpane.__file__).resolve().parents[1]
        bare = []
        for f in sorted(src.rglob("*.py")):
            if f.name == "shellpane.py":
                continue
            for n, line in enumerate(f.read_text().splitlines(), 1):
                if _re.search(
                    r"\.layout\.focus(_next|_previous|_last)?\(", line
                ):
                    bare.append(f"{f.relative_to(src)}:{n}: {line.strip()}")
        self.assertEqual(
            bare,
            [f"ui/screen.py:{self._door()}: self.app.layout.focus(target)"],
            "\n".join(bare),
        )

    def _door(self) -> int:
        from yvsai.ui import screen

        lines = Path(screen.__file__).read_text().splitlines()
        start = next(
            i for i, ln in enumerate(lines) if "def _focus(self, target)" in ln
        )
        return next(
            i + 1
            for i in range(start, len(lines))
            if "self.app.layout.focus(target)" in lines[i]
        )


if __name__ == "__main__":
    unittest.main()
