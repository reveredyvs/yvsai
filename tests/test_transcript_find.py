"""Find in the conversation: ^F, a bar above the composer, every hit marked."""

from __future__ import annotations

import asyncio
import io
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from prompt_toolkit.application.current import create_app_session, set_app
from prompt_toolkit.data_structures import Size
from prompt_toolkit.key_binding.key_processor import KeyPress
from prompt_toolkit.keys import Keys
from prompt_toolkit.layout.mouse_handlers import MouseHandlers
from prompt_toolkit.layout.screen import Screen as PScreen
from prompt_toolkit.layout.screen import WritePosition
from prompt_toolkit.output.vt100 import Vt100_Output

from yvsai.ui import colours, find, keymap, theme
from yvsai.ui import render as R
from yvsai.ui.render import visible_len
from yvsai.ui.screen import Screen, Transcript

_KEYS = {
    "c-f": (Keys.ControlF, "\x06"),
    "enter": (Keys.ControlM, "\r"),
    "up": (Keys.Up, "\x1b[A"),
    "down": (Keys.Down, "\x1b[B"),
    "escape": (Keys.Escape, "\x1b"),
    "c-c": (Keys.ControlC, "\x03"),
    "c-d": (Keys.ControlD, "\x04"),
}


def press(sc, *keys: str) -> None:
    """Keys through the application's own key processor, as a terminal would
    deliver them."""
    kp = sc.app.key_processor
    with set_app(sc.app):
        for k in keys:
            if k in _KEYS:
                kp.feed(KeyPress(*_KEYS[k]))
            else:
                for ch in k:
                    kp.feed(KeyPress(ch, ch))
        kp.process_keys()


class _Find(unittest.TestCase):
    COLS, ROWS = 100, 30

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
        self.sc = Screen(
            theme.get("fool", "night"),
            str(Path(tempfile.mkdtemp()) / "h"),
            self.tr,
            on_submit=self.sent.append,
            on_interrupt=lambda: self.stopped.append(1),
        )
        # No running loop here: the processor's flush timer would ask
        # for one. Escape is eager, so nothing waits on the timer.
        self.sc.app.timeoutlen = None
        self.exited: list[int] = []
        self.sc.app.exit = lambda *a, **k: self.exited.append(1)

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

    def drawn_row(self, r: int) -> str:
        get_line, _n = self.tr.rows()
        return "".join(f[1] for f in get_line(r))

    def styles_on(self, r: int, word: str) -> list[str]:
        """The style of every fragment the frame draws for `word` on composed
        row `r`."""
        get_line, _n = self.tr.rows()
        frags = self.sc.find.lines(get_line)(r)
        return [f[0] for f in frags if f[1] and f[1] in word]


class TheSearch(_Find):
    def test_every_hit_on_a_drawn_row_is_found(self):
        self.tr.write("alpha O_EXCL beta\nnothing here\nO_EXCL and O_EXCL\n")
        press(self.sc, "c-f", "O_EXCL")
        self.assertEqual(len(self.sc.find.hits), 3)
        self.assertIn("of 3", self.sc.find.label())

    def test_typing_goes_to_the_bar_not_the_composer(self):
        press(self.sc, "c-f", "needle")
        self.assertEqual(self.sc.find.query, "needle")
        self.assertEqual(self.sc.input.buffer.text, "")

    def test_lower_case_matches_any_case_and_a_capital_matches_exactly(self):
        self.tr.write("O_EXCL o_excl O_excl\n")
        press(self.sc, "c-f", "o_excl")
        self.assertEqual(len(self.sc.find.hits), 3)
        self.sc.find.buffer.text = "O_excl"
        self.assertEqual(len(self.sc.find.hits), 1)

    def test_a_letter_that_lowers_to_two_moves_no_column(self):
        """`"İ".lower()` is two characters."""
        self.tr.write("İİ before the needle\n")
        press(self.sc, "c-f", "needle")
        (hit,) = self.sc.find.hits
        self.assertEqual(self.drawn_row(hit.row)[hit.c0 : hit.c1], "needle")
        self.assertTrue(
            any("bold" in st for st in self.styles_on(hit.row, "needle"))
        )

    def test_no_match_says_so(self):
        self.tr.write("nothing to see\n")
        press(self.sc, "c-f", "zebra")
        self.assertEqual(self.sc.find.hits, [])
        self.assertIn("no match", self.sc.find.label())

    def test_rows_are_counted_the_way_the_screen_draws_them(self):
        # A block draws several rows from one buffer line, and a
        # dropped row draws none
        self.tr.write("before\n")
        b = self.tr.add_block("call", ["body one", "body two"], "head")
        b.collapsed = False
        self.tr.write("\x00drop\nafter needle\n")
        press(self.sc, "c-f", "needle")
        (hit,) = self.sc.find.hits
        self.assertIn("needle", self.drawn_row(hit.row))
        self.assertEqual(self.drawn_row(hit.row)[hit.c0 : hit.c1], "needle")

    def test_the_search_reads_what_is_drawn(self):
        """The search strips escapes with a regex and the frame reads
        prompt_toolkit's parse of the same row."""
        t = theme.get("fool", "night")
        R.set_sink(self.tr)
        self.addCleanup(R.set_sink, None)
        R.user_line("你好 find the O_EXCL claim, über-fast", t)
        R.code_block(
            "fd = os.open(path, os.O_CREAT | os.O_EXCL)\nx = '日本'\n",
            "python",
            t,
        )
        R.table_block(["| a | b |", "|---|---|", "| 中文 | O_EXCL |"], t)
        R.info("an info line with O_EXCL", t)
        R.warn("a warning, wide: 표", t)
        for row in R.markdown_rows(
            "**bold** and `code` and *em* — a [link](http://x.y) O_EXCL",
            t,
            60,
        ):
            self.tr.write(row + "\n")
        get_line, n = self.tr.rows()
        raw = self.tr._compose().split("\n")
        self.assertEqual(len(raw), n)
        for r in range(n):
            drawn = "".join(
                f[1] for f in get_line(r) if "ZeroWidthEscape" not in f[0]
            )
            with self.subTest(row=r):
                self.assertEqual(find.plain(raw[r]), drawn)


class TheFrame(_Find):
    def setUp(self):
        super().setUp()
        self.tr.write("one needle\ntwo needle\nthree\n")
        press(self.sc, "c-f", "needle")

    def test_a_hit_is_marked_and_the_current_one_differs(self):
        cur = self.sc.find.hits[self.sc.find.current]
        other = next(h for h in self.sc.find.hits if h != cur)
        now = self.styles_on(cur.row, "needle")
        hit = self.styles_on(other.row, "needle")
        self.assertTrue(any("underline" in s for s in hit), hit)
        self.assertTrue(any("bold" in s for s in now), now)
        self.assertFalse(any("bold" in s for s in hit), hit)

    def test_the_search_does_not_run_on_a_frame(self):
        ran = self.sc.find.searches
        for _ in range(3):
            self.grid()
        self.assertEqual(self.sc.find.searches, ran)

    def test_it_runs_again_when_the_query_changes(self):
        ran = self.sc.find.searches
        press(self.sc, "s")
        self.assertEqual(self.sc.find.searches, ran + 1)

    def test_a_stale_mark_is_not_drawn_on_other_text(self):
        hit = self.sc.find.hits[0]
        idx = hit.key[0]
        self.tr.replace_line(idx, "xx needlz")
        styles = self.styles_on(hit.row, "xx needlz")
        self.assertFalse(any("underline" in s for s in styles), styles)

    def test_no_colour_still_marks_both(self):
        with mock.patch.object(
            colours, "detect", return_value=colours.Depth.NONE
        ):
            cur = self.sc.find.hits[self.sc.find.current]
            now = self.styles_on(cur.row, "needle")
        self.assertTrue(any("reverse" in s for s in now), now)

    def test_closing_takes_the_marks_away(self):
        row = self.sc.find.hits[0].row
        press(self.sc, "escape")
        self.assertFalse(self.sc.find.is_open)
        styles = self.styles_on(row, "needle")
        self.assertFalse(any("underline" in s for s in styles), styles)


class Moving(_Find):
    def setUp(self):
        super().setUp()
        self.tr.write("a needle\nb needle\nc needle\n")
        press(self.sc, "c-f", "needle")

    def test_enter_and_down_go_to_the_next_and_up_to_the_previous(self):
        f = self.sc.find
        f.current = 0
        press(self.sc, "enter")
        self.assertEqual(f.current, 1)
        press(self.sc, "down")
        self.assertEqual(f.current, 2)
        press(self.sc, "up")
        self.assertEqual(f.current, 1)

    def test_it_wraps_round(self):
        f = self.sc.find
        f.current = 2
        press(self.sc, "enter")
        self.assertEqual(f.current, 0)
        press(self.sc, "up")
        self.assertEqual(f.current, 2)

    def test_enter_in_the_bar_never_sends_anything(self):
        press(self.sc, "enter", "enter")
        self.assertEqual(self.sent, [])

    def test_the_count_follows(self):
        f = self.sc.find
        f.current = 0
        press(self.sc, "enter")
        self.assertIn("2 of 3", f.label())


class Folds(_Find):
    """Tool output is folded by default, so a find over drawn rows alone would
    miss most of what anybody looks for."""

    def setUp(self):
        super().setUp()
        self.tr.write("first needle\n")
        self.blk = self.tr.add_block(
            "call", ["inside", "a needle in the fold"], "Read  x.py"
        )
        self.tr.write("last needle\n")
        press(self.sc, "c-f", "needle")

    def test_a_hit_in_a_fold_is_counted_and_said(self):
        self.assertEqual(len(self.sc.find.hits), 3)
        self.assertIn("1 in folds", self.sc.find.label())

    def test_typing_never_opens_a_fold(self):
        self.assertTrue(self.blk.collapsed)
        cur = self.sc.find.hits[self.sc.find.current]
        self.assertIsNotNone(cur.row)

    def test_reaching_it_opens_the_block_and_marks_the_row(self):
        f = self.sc.find
        f.current = 0
        press(self.sc, "enter")
        self.assertFalse(self.blk.collapsed)
        cur = f.hits[f.current]
        self.assertIsNotNone(cur.row)
        self.assertIn("a needle in the fold", self.drawn_row(cur.row))
        self.assertTrue(
            any("bold" in s for s in self.styles_on(cur.row, "needle"))
        )

    def test_moving_on_folds_it_again_as_it_was(self):
        f = self.sc.find
        f.current = 0
        press(self.sc, "enter", "enter")
        self.assertTrue(self.blk.collapsed)
        self.assertFalse(self.blk.reopened)

    def test_closing_on_it_leaves_it_open_as_if_opened_by_hand(self):
        f = self.sc.find
        f.current = 0
        press(self.sc, "enter", "escape")
        self.assertFalse(self.blk.collapsed)
        self.assertTrue(self.blk.reopened)


class WhatFindOpenedOutlivesNothing(_Find):
    """The blocks the bar opened were remembered by anchor, an absolute index
    into the buffer."""

    def open_a_fold(self):
        """Ten lines, a folded block whose body holds the hit, reached with
        Enter so the bar opens it, then a query only a drawn row matches."""
        for n in range(10):
            self.tr.write(f"line {n}\n")
        self.blk = self.tr.add_block(
            "call", ["inside", "a needle in the fold"], "Read  x.py"
        )
        self.tr.write("\n")
        self.tr.write("a drawn row\n")
        press(self.sc, "c-f", "needle", "enter")
        self.assertFalse(self.blk.collapsed, "the bar did not open it")
        self.sc.find.buffer.text = "drawn row"
        self.assertIsNone(self.sc.find.hits[self.sc.find.current].fold)
        self.assertFalse(self.blk.collapsed)

    def hand_opened(self):
        b = self.tr.add_block("call", ["by hand"], "Bash  ls")
        self.tr.write("\n")
        self.tr.toggle(b)  # a click: open, and `reopened`
        return b

    def test_closing_folds_what_it_opened(self):
        self.open_a_fold()
        press(self.sc, "escape")
        self.assertTrue(self.blk.collapsed)

    def test_a_clear_and_another_conversation_at_the_same_rows(self):
        self.open_a_fold()
        old = self.blk.anchor
        self.tr.clear()
        for n in range(10):
            self.tr.write(f"other {n}\n")
        mine = self.hand_opened()
        self.assertEqual(mine.anchor, old, "the collision was not built")
        press(self.sc, "escape")
        self.assertFalse(mine.collapsed, "closing the bar folded it")
        self.assertTrue(mine.reopened)

    def test_a_trim_that_moves_another_block_onto_the_old_row(self):
        self.tr.max_lines = 50
        room = max(1, min(self.tr.TRIM, self.tr.max_lines // 10))
        self.open_a_fold()
        old = cut = self.blk.anchor
        # A hand-opened block `cut` rows below, so the trim that takes
        # `cut` rows off the top puts it on the old anchor.
        while len(self.tr.lines) - 1 < old + cut:
            self.tr.write("filler\n")
        mine = self.hand_opened()
        self.assertEqual(mine.anchor, old + cut)
        before = self.tr.cuts
        k = self.tr.max_lines - room + cut - len(self.tr.lines)
        self.tr.write("x\n" * k)
        self.assertEqual(self.tr.cuts, before + 1, "no trim")
        self.assertEqual(mine.anchor, old, "the collision was not built")
        press(self.sc, "escape")
        self.assertFalse(mine.collapsed, "closing the bar folded it")
        self.assertTrue(mine.reopened)
        self.assertIs(self.tr.blocks.get(self.blk.anchor), self.blk)
        self.assertTrue(self.blk.collapsed)

    def test_after_a_trim_the_block_being_read_stays_open(self):
        """Keyed on the block, the other half of the rule holds across a trim:
        the block the current hit is in stays open on close."""
        self.tr.max_lines = 60
        for n in range(10):
            self.tr.write(f"line {n}\n")
        first = self.tr.add_block("call", ["one needle"], "Read  a.py")
        self.tr.write("\n")
        second = self.tr.add_block("call", ["two needle"], "Read  b.py")
        self.tr.write("\n")
        press(self.sc, "c-f", "needle", "enter", "enter")
        self.assertTrue(first.collapsed, "moving on folded it again")
        self.assertFalse(second.collapsed)
        before = self.tr.cuts
        while self.tr.cuts == before:
            self.tr.write("more\n")
        self.assertIs(self.tr.blocks.get(second.anchor), second)
        press(self.sc, "escape")
        self.assertFalse(second.collapsed, "the one being read folded")
        self.assertTrue(second.reopened)
        self.assertTrue(first.collapsed)

    def test_a_cleared_conversation_holds_no_block_once_the_bar_moves(self):
        self.open_a_fold()
        self.tr.clear()
        self.tr.write("nothing to find\n")
        press(self.sc, "enter")
        self.assertEqual(len(self.sc.find._opened), 0)


class DeepInAFold(_Find):
    """A folded body is one entry in the index, its rows told apart only for a
    hit inside it, by counting newlines."""

    def setUp(self):
        super().setUp()
        self.tr.write("first needle\n")
        self.blk = self.tr.add_block(
            "call",
            [
                "one",
                "\x1b[31mtwo\x1b[0m",
                "three",
                "\x1b[1mx\x1b[0m four needle and needle",
            ],
            "Read  x.py",
        )
        self.tr.write("last\n")
        press(self.sc, "c-f", "needle")

    def test_each_hit_lands_on_its_row_and_column(self):
        f = self.sc.find
        self.assertEqual(len(f.hits), 3)
        folded = [h for h in f.hits if h.row is None]
        self.assertEqual([h.key[2:] for h in folded], [(3, 7), (3, 18)])
        f.current = 0
        for _ in range(2):
            press(self.sc, "enter")
            cur = f.hits[f.current]
            row = self.drawn_row(cur.row)
            self.assertIn("four needle and needle", row)
            self.assertEqual(row[cur.c0 : cur.c1], "needle")
            self.assertTrue(
                any("bold" in st for st in self.styles_on(cur.row, "needle"))
            )
        self.assertEqual(f.hits[f.current].c0 - f.hits[f.current - 1].c0, 11)


class TheKeyboard(_Find):
    def test_ctrl_f_opens_and_takes_the_keyboard(self):
        press(self.sc, "c-f")
        self.assertTrue(self.sc.find.is_open)
        self.assertTrue(self.sc.find.focused())

    def test_a_question_mark_is_text_in_the_bar(self):
        press(self.sc, "c-f", "why?")
        self.assertEqual(self.sc.find.query, "why?")
        self.assertFalse(self.sc._help)

    def test_typing_in_the_bar_does_not_answer_a_card(self):
        """The approval letters answer only with nothing typed, and the
        composer is empty while the bar has the keyboard."""
        got = []
        press(self.sc, "c-f")
        self.sc._appr = {"title": "run this?", "resolve": got.append}
        self.sc._resolve_approval = got.append
        press(self.sc, "s")
        self.assertEqual(got, [])
        self.assertEqual(self.sc.find.query, "s")

    def test_enter_under_a_card_answers_the_card(self):
        got = []
        self.tr.write("x needle\n")
        press(self.sc, "c-f", "needle")
        self.sc._appr = {"title": "run this?"}
        self.sc._resolve_approval = got.append
        press(self.sc, "enter")
        self.assertEqual(len(got), 1)

    def test_ctrl_f_under_a_card_does_nothing(self):
        self.sc._appr = {"title": "run this?"}
        press(self.sc, "c-f")
        self.assertFalse(self.sc.find.is_open)

    def test_escape_closes_it_and_gives_the_keyboard_back(self):
        press(self.sc, "c-f", "q", "escape")
        self.assertFalse(self.sc.find.is_open)
        self.assertFalse(self.sc.find.focused())
        self.assertEqual(self.stopped, [])

    def test_escape_closes_it_before_a_panel_and_leaves_the_turn(self):
        self.sc.busy = True
        press(self.sc, "c-f")
        self.sc.show_aside("a panel", "text")
        press(self.sc, "escape")
        self.assertFalse(self.sc.find.is_open)
        self.assertIsNotNone(self.sc._aside)
        self.assertEqual(self.stopped, [])

    def test_ctrl_c_closes_it_and_does_not_quit(self):
        press(self.sc, "c-f", "c-c")
        self.assertFalse(self.sc.find.is_open)
        self.assertEqual(self.exited, [])

    def test_ctrl_d_in_the_bar_does_not_quit(self):
        press(self.sc, "c-f", "c-d")
        self.assertEqual(self.exited, [])

    def ask_from_a_worker(self):
        """A question card the way a turn puts one up: `ask_question` on the
        worker's thread, parked until the card is answered."""
        import threading

        from yvsai.core.ask import normalise

        q = normalise(
            {
                "question": "Which one?",
                "header": "Pick",
                "options": [
                    {"label": "here", "description": "a"},
                    {"label": "there", "description": "b"},
                ],
            }
        )
        got: list = []
        worker = threading.Thread(
            target=lambda: got.append(self.sc.ask_question([q], 5.0)),
            daemon=True,
        )
        worker.start()
        for _ in range(200):
            if self.sc._ask is not None:
                break
            threading.Event().wait(0.01)
        self.assertIsNotNone(self.sc._ask, "the question never opened")
        self.assertFalse(self.sc.find.focused(), "the card took no keyboard")
        return worker, got

    def assert_the_bar_has_the_keyboard(self):
        self.assertTrue(self.sc.find.focused())
        self.assertIs(self.sc.context(), keymap.Ctx.FIND)
        before = self.sc.find.query
        press(self.sc, "x")
        self.assertEqual(self.sc.find.query, before + "x")
        self.assertEqual(self.sc.input.buffer.text, "")
        press(self.sc, "enter")
        self.assertEqual(self.sent, [])

    def test_answering_a_question_gives_the_keyboard_back_to_the_bar(self):
        """`_resolve_ask` gave the keyboard to the composer, whatever was open:
        the bar stayed up, the footer said `next`, and the letters and Enter
        went to the composer under it."""
        self.tr.write("one needle\nanother needle\n")
        self.sc.input.buffer.text = "a draft"
        press(self.sc, "c-f", "needle")
        worker, got = self.ask_from_a_worker()
        press(self.sc, "enter")
        worker.join(1.0)
        self.assertEqual(len(got), 1, "the card was not answered")
        self.sc.input.buffer.text = ""
        self.assert_the_bar_has_the_keyboard()

    def test_skipping_a_question_with_escape_gives_it_back_too(self):
        self.tr.write("one needle\n")
        press(self.sc, "c-f", "needle")
        worker, got = self.ask_from_a_worker()
        press(self.sc, "escape")
        worker.join(1.0)
        self.assertIsNone(self.sc._ask)
        self.assertTrue(self.sc.find.is_open, "Esc on the card shut the bar")
        self.assert_the_bar_has_the_keyboard()

    def test_cancelling_a_secret_gives_it_back_too(self):
        press(self.sc, "c-f", "needle")
        self.sc._secret = {"label": "key"}
        self.sc._grab_focus()
        press(self.sc, "escape")
        self.assertIsNone(self.sc._secret)
        self.assert_the_bar_has_the_keyboard()

    def test_the_footer_says_how_to_move_and_close(self):
        press(self.sc, "c-f")
        line = "".join(t for _s, t in self.sc._status_line())
        self.assertIn("esc", line)
        self.assertIn("next", line)


class TheBar(_Find):
    def opening_rule(self, rows) -> int:
        return next(
            i
            for i, r in enumerate(rows)
            if r.startswith("◤") and "find" not in r
        )

    def test_it_is_a_box_above_the_composer(self):
        self.tr.write("x needle\n")
        press(self.sc, "c-f", "needle")
        rows = self.grid()
        top = self.opening_rule(rows)
        self.assertIn("find", rows[top - 3])
        self.assertIn("1 of 1", rows[top - 3])
        self.assertIn("needle", rows[top - 2])
        self.assertTrue(rows[top - 1].startswith("◣"))

    def test_under_a_panel_it_is_one_row(self):
        self.tr.write("x needle\n")
        press(self.sc, "c-f", "needle")
        self.sc.show_aside("a panel", "text")
        rows = self.grid()
        top = self.opening_rule(rows)
        self.assertIn("find", rows[top - 1])
        self.assertIn("needle", rows[top - 1])

    def test_a_long_query_crops_and_never_wraps(self):
        """Every window of the bar crops."""
        self.tr.write("x\n")
        press(self.sc, "c-f", "日本語の検索 " * 12)
        for cols in (100, 80, 60):
            self.cols = cols
            with self.subTest(cols=cols, shape="box"):
                rows = self.grid()
                top = self.opening_rule(rows)
                rule = rows[top - 3].rstrip()
                self.assertIn("find", rule)
                self.assertTrue(rule.endswith("◥"), rule)
                self.assertLessEqual(visible_len(rule), cols)
                self.assertTrue(rows[top - 1].startswith("◣"))
            self.sc.show_aside("p", "x")
            with self.subTest(cols=cols, shape="row"):
                rows = self.grid()
                top = self.opening_rule(rows)
                self.assertIn("find", rows[top - 1])
                self.assertIn("日本", rows[top - 1])
                self.assertNotIn("日本", rows[top - 2])
            self.sc._aside = None


class SmallWindows(_Find):
    """The bar is rows the cards and panels did not budget for."""

    def check(self, rows: int, cols: int = 80):
        self.rows, self.cols = rows, cols
        drawn = "\n".join(self.grid())
        self.assertNotIn("too small", drawn.lower())
        self.assertIn("find", drawn)

    def setUp(self):
        super().setUp()
        for i in range(60):
            self.tr.write(f"row {i} needle\n")
        press(self.sc, "c-f", "needle")

    def test_a_long_panel(self):
        self.sc.show_aside("p", "\n".join(f"line {i}" for i in range(80)))
        for rows in (24, 14):
            with self.subTest(rows=rows):
                self.check(rows)

    def test_the_keys_overlay(self):
        self.sc._help = True
        for rows in (24, 14):
            with self.subTest(rows=rows):
                self.check(rows)

    def test_an_approval_card(self):
        # A short command: a card of forty lines is "too small" at
        # fourteen rows with the bar shut, which is the card's to
        # solve.
        self.sc._appr = {
            "command": "rm -rf build && make",
            "description": "a rebuild",
            "asker": None,
        }
        for rows in (24, 14):
            with self.subTest(rows=rows):
                self.check(rows)

    def test_a_question_card(self):
        from yvsai.core.ask import Option, Question

        self.sc._open_ask(
            [
                Question(
                    question="Which one?",
                    options=[
                        Option(label=f"choice {i}", description="d " * 30)
                        for i in range(12)
                    ],
                )
            ]
        )
        for rows in (24, 14):
            with self.subTest(rows=rows):
                self.check(rows)


class Scrolling(_Find):
    def setUp(self):
        super().setUp()
        for i in range(200):
            word = "needle" if i in (10, 150) else "hay"
            self.tr.write(f"line {i:03d} {word}\n")
        self.grid()

    def visible(self, text: str) -> bool:
        return any(text in r for r in self.grid())

    def test_each_move_brings_the_current_hit_into_view(self):
        press(self.sc, "c-f", "needle")
        self.grid()
        for key, want in (
            ("up", "line 010"),
            ("down", "line 150"),
            ("down", "line 010"),
        ):
            press(self.sc, key)
            with self.subTest(key=key, want=want):
                self.assertTrue(self.visible(want))


class _OneHolder:
    """The transcript's lock, refusing to be taken twice by one thread."""

    def __init__(self):
        import threading

        self._lock = threading.Lock()
        self._owner = None
        self._ident = threading.get_ident

    def __enter__(self):
        if self._owner == self._ident():
            raise AssertionError("the transcript's lock was taken twice")
        self._lock.acquire()
        self._owner = self._ident()

    def __exit__(self, *exc):
        self._owner = None
        self._lock.release()


class EveryDoorOpensAFoldAtTheNewWidth(_Find):
    """A resize passes a folded body by and the opening draws it
    (`Transcript._freshen`, under the transcript's lock)."""

    TEXT = (
        "The permission mode is read once at boot and the needle is the "
        "setting nobody changed, so the gate answered from a value that "
        "was already stale by the second turn of the session."
    )

    def setUp(self):
        super().setUp()
        self.tr._lock = _OneHolder()
        self.tr.write("before\n")
        self.blk = self.tr.add_block(
            "reasoning",
            R.think_body([self.TEXT], 100),
            "┆ ✵ Think  the permission mode… ⋯",
            source=[self.TEXT],
        )
        self.tr.write("after\n")
        self.tr.rebake(
            50,
            lambda row, w: row,
            lambda src, w, kind: R.think_body(list(src), w),
        )
        self.assertTrue(self.blk.owed)

    def opened_at_fifty(self):
        self.assertFalse(self.blk.collapsed)
        self.assertEqual(self.blk.lines, R.think_body([self.TEXT], 50))

    def test_find(self):
        press(self.sc, "c-f", "needle")
        f = self.sc.find
        f.current = next(i for i, h in enumerate(f.hits) if h.row is None)
        press(self.sc, "enter")
        self.opened_at_fifty()

    def test_a_click(self):
        from prompt_toolkit.data_structures import Point
        from prompt_toolkit.mouse_events import (
            MouseButton,
            MouseEvent,
            MouseEventType,
        )

        y = next(r for r in range(10) if self.tr.block_at_line(r) is self.blk)
        for kind in (MouseEventType.MOUSE_DOWN, MouseEventType.MOUSE_UP):
            self.sc._on_mouse(
                MouseEvent(
                    position=Point(x=4, y=y),
                    event_type=kind,
                    button=MouseButton.LEFT,
                    modifiers=frozenset(),
                )
            )
        self.opened_at_fifty()

    def test_the_fold_key(self):
        self.tr.toggle_folds("reasoning")
        self.opened_at_fifty()


if __name__ == "__main__":
    unittest.main()
