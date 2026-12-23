"""`!` and `!!` put the composer in shell mode, and the line sent is still the
line typed.
"""

from __future__ import annotations

import asyncio
import io
import tempfile
import unittest
from pathlib import Path

from prompt_toolkit.application.current import create_app_session, set_app
from prompt_toolkit.data_structures import Size
from prompt_toolkit.key_binding.key_processor import KeyPress
from prompt_toolkit.keys import Keys
from prompt_toolkit.layout.mouse_handlers import MouseHandlers
from prompt_toolkit.layout.screen import Screen as PScreen
from prompt_toolkit.layout.screen import WritePosition
from prompt_toolkit.output.vt100 import Vt100_Output

from yvsai.ui import theme
from yvsai.ui.screen import Screen, Transcript

_KEYS = {
    "enter": (Keys.ControlM, "\r"),
    "escape": (Keys.Escape, "\x1b"),
    "bs": (Keys.ControlH, "\x7f"),
    "home": (Keys.Home, "\x1b[H"),
    "c-a": (Keys.ControlA, "\x01"),
    "left": (Keys.Left, "\x1b[D"),
    "c-c": (Keys.ControlC, "\x03"),
    "up": (Keys.Up, "\x1b[A"),
}


def press(sc, *keys: str) -> None:
    """Keys through the application's own key processor, as a terminal would
    deliver them."""
    kp = sc.app.key_processor

    async def go():
        with set_app(sc.app):
            for k in keys:
                if k in _KEYS:
                    kp.feed(KeyPress(*_KEYS[k]))
                else:
                    for ch in k:
                        kp.feed(KeyPress(ch, ch))
            kp.process_keys()
            await asyncio.sleep(0)

    asyncio.run(go())


class _Composer(unittest.TestCase):
    COLS, ROWS = 80, 24

    def setUp(self):
        self.cols, self.rows = self.COLS, self.ROWS
        out = io.StringIO()
        vt = Vt100_Output(
            out,
            lambda: Size(rows=self.rows, columns=self.cols),
            term="xterm",
        )
        ctx = create_app_session(output=vt)
        ctx.__enter__()
        self.addCleanup(ctx.__exit__, None, None, None)
        self.tr = Transcript()
        self.sent: list[str] = []
        self.stopped: list[int] = []
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.sc = Screen(
            theme.get("fool", "night"),
            str(Path(tmp.name) / "h"),
            self.tr,
            on_submit=self.sent.append,
            on_interrupt=lambda: self.stopped.append(1),
        )
        # No running loop here: the processor's flush timer would ask
        # for one. Escape is eager, so nothing waits on the timer.
        self.sc.app.timeoutlen = None
        self.sc.app.exit = lambda *a, **k: None

    def grid(self) -> list[str]:
        ps, mh = PScreen(), MouseHandlers()
        # A FormattedTextControl keeps its fragments for one render,
        # keyed by this counter, which only a real redraw moves.
        self.sc.app.render_counter += 1

        async def draw():
            with set_app(self.sc.app):
                self.sc.app.layout.container.write_to_screen(
                    ps,
                    mh,
                    WritePosition(0, 0, self.cols, self.rows),
                    "",
                    False,
                    None,
                )
                ps.draw_all_floats()

        asyncio.run(draw())
        return [
            "".join(ps.data_buffer[y][x].char for x in range(self.cols))
            for y in range(self.rows)
        ]

    def composer_row(self) -> str:
        """The row under the opening rule: the prompt and the text."""
        rows = self.grid()
        top = next(i for i, r in enumerate(rows) if "Ready" in r)
        return rows[top + 1].rstrip()

    def prompt(self) -> str:
        return "".join(t for _s, t in self.sc._prompt_fragments())

    @property
    def text(self) -> str:
        return self.sc.input.buffer.text


class TheMarkIsThePrompt(_Composer):
    def test_a_bang_on_an_empty_composer_is_the_prompt_not_text(self):
        press(self.sc, "!")
        self.assertEqual(self.prompt(), " ! ")
        # The buffer keeps it: the line is still `!…` to everything
        # that reads the buffer.
        self.assertEqual(self.text, "!")
        self.assertEqual(self.composer_row(), " !")

    def test_what_follows_is_the_text_and_the_mark_is_drawn_once(self):
        press(self.sc, "!echo hi")
        self.assertEqual(self.composer_row(), " ! echo hi")

    def test_a_second_bang_is_the_double_mark(self):
        press(self.sc, "!!echo hi")
        self.assertEqual(self.prompt(), " !! ")
        self.assertEqual(self.composer_row(), " !! echo hi")

    def test_at_rest_the_prompt_is_the_skins(self):
        # The control: nothing typed, and a plain message, keep `❯`.
        resting = f" {self.sc.theme.prompt} "
        self.assertEqual(self.prompt(), resting)
        press(self.sc, "hello !")
        self.assertEqual(self.prompt(), resting)
        self.assertEqual(self.composer_row(), f"{resting}hello !")

    def test_the_mark_holds_while_a_turn_runs(self):
        # The busy glyph says a turn runs; the mark says what Enter
        # does, and is the mode's one sign under NO_COLOR.
        self.sc.busy = True
        press(self.sc, "!!ls")
        self.assertEqual(self.prompt(), " !! ")


class TheLineSentIsTheLineTyped(_Composer):
    def test_enter_sends_the_bang_line_byte_for_byte(self):
        press(self.sc, "!echo hi", "enter")
        self.assertEqual(self.sent, ["!echo hi"])

    def test_enter_sends_the_double_bang_line_byte_for_byte(self):
        press(self.sc, "!!echo hi", "enter")
        self.assertEqual(self.sent, ["!!echo hi"])

    def test_the_mode_ends_with_the_send(self):
        press(self.sc, "!echo hi", "enter")
        self.assertEqual(self.prompt(), f" {self.sc.theme.prompt} ")

    def test_mid_turn_the_line_is_handed_on_as_typed(self):
        # The app queues it (`Repl._submit`); the screen hands it on.
        self.sc.busy = True
        press(self.sc, "!ls", "enter")
        self.assertEqual(self.sent, ["!ls"])

    def test_ctrl_c_clears_the_line_and_the_mode_with_it(self):
        press(self.sc, "!ls", "c-c")
        self.assertEqual(self.text, "")
        self.assertEqual(self.prompt(), f" {self.sc.theme.prompt} ")


class BackspaceStepsTheModeDown(_Composer):
    def test_from_double_to_single_to_none(self):
        press(self.sc, "!!")
        press(self.sc, "bs")
        self.assertEqual(self.prompt(), " ! ")
        self.assertEqual(self.text, "!")
        press(self.sc, "bs")
        self.assertEqual(self.prompt(), f" {self.sc.theme.prompt} ")
        self.assertEqual(self.text, "")

    def test_at_the_start_of_the_text_it_takes_the_mark(self):
        # The mark is the character before the cursor there, as the
        # prompt draws it: Backspace deletes what is left of the
        # cursor, everywhere.
        press(self.sc, "!ls", "home", "bs")
        self.assertEqual(self.text, "ls")
        self.assertEqual(self.prompt(), f" {self.sc.theme.prompt} ")


class TheCursorStaysAfterTheMark(_Composer):
    def test_home_goes_to_the_start_of_the_text(self):
        # Before the mark is a place nothing draws: a key typed there
        # would land in front of `!` and end the mode under the cursor.
        press(self.sc, "!ls", "home")
        self.assertEqual(self.sc.input.buffer.cursor_position, 1)
        press(self.sc, "x")
        self.assertEqual(self.text, "!xls")

    def test_every_route_to_the_line_start_is_held(self):
        for keys in (("c-a",), ("left", "left", "left", "left")):
            with self.subTest(keys=keys):
                self.sc.input.buffer.reset()
                press(self.sc, "!!ls", *keys)
                self.assertEqual(self.sc.input.buffer.cursor_position, 2)

    def test_a_line_set_whole_puts_the_cursor_after_the_mark(self):
        from prompt_toolkit.document import Document

        self.sc.input.buffer.document = Document("!!make", 0)
        self.assertEqual(self.sc.input.buffer.cursor_position, 2)


class EscapeKeepsItsLadder(_Composer):
    def test_idle_a_bare_mark_is_left(self):
        press(self.sc, "!!", "escape")
        self.assertEqual(self.text, "")
        self.assertEqual(self.prompt(), f" {self.sc.theme.prompt} ")

    def test_a_command_being_written_is_kept(self):
        press(self.sc, "!ls", "escape")
        self.assertEqual(self.text, "!ls")

    def test_a_running_turn_is_stopped_first_and_the_mode_stays(self):
        self.sc.busy = True
        press(self.sc, "!", "escape")
        self.assertEqual(self.stopped, [1])
        self.assertEqual(self.text, "!")

    def test_leaving_it_is_not_the_first_of_a_double_escape(self):
        # Esc Esc on an empty composer opens the rewind picker; a press
        # that left the mode acted, so it starts no double.
        opened = []
        import yvsai.ui.rewind_pick as rp

        real = rp.open
        rp.open = lambda sc: opened.append(1)
        self.addCleanup(setattr, rp, "open", real)
        press(self.sc, "!", "escape", "escape")
        self.assertEqual(opened, [])


class BothRulesWearTheMode(_Composer):
    def rule(self, top: bool):
        return self.sc._rule_frags(top)

    def chrome(self, frags) -> list[str]:
        # Every fragment that draws the rule itself: its fill.
        return [st for st, tx in frags if "━" in tx]

    def test_at_rest_neither_rule_is_the_modes(self):
        for top in (True, False):
            with self.subTest(top=top):
                styles = [st for st, _ in self.rule(top)]
                self.assertNotIn("class:shell.mode", styles)

    def test_in_the_mode_every_cell_of_both_rules_is_the_modes(self):
        press(self.sc, "!ls")
        for top in (True, False):
            with self.subTest(top=top):
                frags = self.rule(top)
                self.assertTrue(self.chrome(frags))
                self.assertEqual(
                    set(self.chrome(frags)), {"class:shell.mode"}, frags
                )

    def test_and_while_a_turn_runs_its_readout_keeps_its_own_words(self):
        self.sc.busy = True
        self.sc._spin_elapsed = 5.0
        self.sc._spin_word = "Working"
        press(self.sc, "!ls")
        frags = self.rule(True)
        self.assertEqual(set(self.chrome(frags)), {"class:shell.mode"})
        text = "".join(t for _s, t in frags)
        self.assertIn("Working", text)

    def test_the_mark_is_the_accent_in_bold(self):
        # A `!` is one thin glyph, and looked at in a real terminal it
        # read fainter than the rules round it
        press(self.sc, "!")
        (style, _text) = self.sc._prompt_fragments()[0]
        cls = style.split(":", 1)[1]
        self.assertEqual(
            self.sc._styles()[cls], f"{self.sc.theme.accent} bold"
        )

    def test_the_colour_is_the_accent_role_and_not_the_rules(self):
        # A ruling: the accent is this program's colour for the thing
        # in front of you (a chosen word, the pointer, a dialog's
        # title), fitted on every skin
        styles = self.sc._styles()
        self.assertEqual(styles["shell.mode"], self.sc.theme.accent)
        self.assertNotEqual(styles["shell.mode"], styles["rule"])


class TheClosingRuleSaysWhatEnterDoes(_Composer):
    def closing(self, cols: int) -> str:
        return "".join(t for _s, t in self.sc._closing_rule(cols))

    def test_single_mark_says_the_model_replies(self):
        press(self.sc, "!")
        text = self.closing(80)
        self.assertIn("! shell · runs here, then the model replies", text)

    def test_double_mark_says_it_runs_here_for_later(self):
        press(self.sc, "!!")
        text = self.closing(80)
        self.assertIn("!! shell · runs here, the model sees it later", text)

    def test_what_you_talk_to_is_the_shell_not_the_model(self):
        # The rule says what the composer talks to
        self.sc.slate = lambda: "stub-large-2"
        self.sc.slate_mode = lambda: ("Yolo", "class:mode.yolo")
        press(self.sc, "!ls")
        text = self.closing(80)
        self.assertNotIn("stub-large-2", text)
        self.assertNotIn("Yolo", text)

    def test_it_fits_sixty_columns_whole(self):
        from yvsai.ui.render import visible_len

        for typed in ("!", "!!"):
            with self.subTest(typed=typed):
                self.sc.input.buffer.reset()
                press(self.sc, typed)
                text = self.closing(60)
                self.assertEqual(visible_len(text), 60)
                self.assertIn("runs here", text)

    def test_narrower_it_keeps_the_mark_then_the_rule(self):
        from yvsai.ui.render import visible_len

        press(self.sc, "!!")
        text = self.closing(20)
        self.assertEqual(visible_len(text), 20)
        self.assertIn("!! shell", text)
        self.assertNotIn("runs", text)
        bare = self.closing(9)
        self.assertEqual(visible_len(bare), 9)
        self.assertNotIn("shell", bare)

    def test_drawn_under_the_composer_on_the_screen(self):
        press(self.sc, "!echo hi")
        rows = self.grid()
        at = next(i for i, r in enumerate(rows) if " ! echo hi" in r)
        self.assertIn(
            "! shell · runs here, then the model replies", rows[at + 1]
        )


class TheFooterSaysTheModesKeys(_Composer):
    """`Screen.context()` is what Escape answers and what the status line says,
    in one order."""

    def keys(self) -> str:
        return "".join(t for _s, t in self.sc._status_line())

    def test_idle_in_the_mode_is_its_own_context(self):
        from yvsai.ui import keymap

        self.assertIs(self.sc.context(), keymap.Ctx.IDLE)
        press(self.sc, "!ls")
        self.assertIs(self.sc.context(), keymap.Ctx.BANG)

    def test_a_running_turn_is_still_the_busy_footer(self):
        # Escape stops the turn first, so the footer says that.
        from yvsai.ui import keymap

        self.sc.busy = True
        press(self.sc, "!ls")
        self.assertIs(self.sc.context(), keymap.Ctx.BUSY)

    def test_enter_says_run_and_the_resting_keys_are_not_offered(self):
        press(self.sc, "!ls")
        line = self.keys()
        self.assertIn("enter run", line)
        self.assertNotIn("commands", line)
        self.assertNotIn("? keys", line)

    def test_esc_is_offered_only_where_it_leaves(self):
        press(self.sc, "!")
        self.assertIn("esc leave shell mode", self.keys())
        press(self.sc, "ls")
        self.assertNotIn("esc", self.keys())

    def test_the_corner_stays_free_for_a_toast(self):
        # A shell line is the composer, not a view over the transcript.
        press(self.sc, "!ls")
        self.assertTrue(self.sc.corner_free())


class EveryWayALineArrives(_Composer):
    """The mode is read off the line, so a paste or a recall enters it with
    nothing of its own; held here because each is a path a user takes, and a
    stored mode would have needed code on every one."""

    def test_a_pasted_line_enters_the_matching_mode(self):
        kp = self.sc.app.key_processor

        async def go():
            with set_app(self.sc.app):
                kp.feed(KeyPress(Keys.BracketedPaste, "!!ls -la"))
                kp.process_keys()
                await asyncio.sleep(0)

        asyncio.run(go())
        self.assertEqual(self.text, "!!ls -la")
        self.assertEqual(self.composer_row(), " !! ls -la")

    def test_a_recalled_line_enters_the_matching_mode(self):
        # ↑ with text in the box walks the history (`Screen._keys`).
        self.sc.input.buffer.history.append_string("!!make test")
        kp = self.sc.app.key_processor

        async def go():
            with set_app(self.sc.app):
                self.sc.input.buffer.load_history_if_not_yet_loaded()
                for _ in range(5):
                    await asyncio.sleep(0)
                for k in ("x", (Keys.Up, "\x1b[A")):
                    kp.feed(
                        KeyPress(*k)
                        if isinstance(k, tuple)
                        else KeyPress(k, k)
                    )
                kp.process_keys()
                await asyncio.sleep(0)

        asyncio.run(go())
        self.assertEqual(self.text, "!!make test")
        self.assertEqual(self.prompt(), " !! ")

    def test_a_path_after_the_mark_opens_no_palette(self):
        # `/usr/bin/ls` is not a command, and the palette is a view
        # over a line that STARTS with `/`.
        press(self.sc, "!/usr/bin/ls")
        self.assertFalse(self.sc._palette_open())
        rows = self.grid()
        self.assertFalse(any("commands" in r and "match" in r for r in rows))

    def test_the_empty_composer_keys_are_text_after_a_bare_mark(self):
        # An approval card's letters answer only with nothing typed,
        # and `?` opens the keys only then: a mark is something typed.
        self.sc._appr = {"command": "rm -rf build", "description": "d"}
        press(self.sc, "!", "o", "?")
        self.assertIsNotNone(self.sc._appr, "`o` answered the card")
        self.assertFalse(self.sc._help, "? opened the keys overlay")
        self.assertEqual(self.text, "!o?")


if __name__ == "__main__":
    unittest.main()


class SentLinesAreHistory(_Composer):
    """↑ recalls what was sent."""

    def up_after(self, typed: str) -> str:
        """Type `typed`, then ↑, with the history loaded as a frame loads it
        (`BufferControl.create_content`)."""
        buf = self.sc.input.buffer

        async def load():
            with set_app(self.sc.app):
                buf.load_history_if_not_yet_loaded()
                for _ in range(5):
                    await asyncio.sleep(0)

        asyncio.run(load())
        press(self.sc, typed, "up")
        return buf.text

    def test_a_sent_line_comes_back_on_up(self):
        press(self.sc, "hello there", "enter")
        self.assertEqual(self.sent, ["hello there"])
        self.assertEqual(self.sc.input.buffer.text, "")
        self.assertEqual(self.up_after("h"), "hello there")

    def test_it_is_kept_for_the_next_start(self):
        press(self.sc, "/model", "enter")
        hist = self.sc.input.buffer.history
        self.assertIn("/model", list(hist.load_history_strings()))

    def test_a_bang_line_recalls_into_its_mode(self):
        from yvsai.ui import screen as S

        press(self.sc, "!echo hi", "enter")
        text = self.up_after("!")
        self.assertEqual(text, "!echo hi")
        self.assertEqual(S.shell_mark(text), "!")
