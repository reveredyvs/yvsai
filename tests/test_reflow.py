"""The feed follows the window: every row drawn at one width is drawn again at
the next.
"""

from __future__ import annotations

import asyncio
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))


class _Frame(unittest.TestCase):
    """A real Screen over a real Transcript, the width hook installed as
    `boot()` installs it."""

    def setUp(self):
        from prompt_toolkit.application import create_app_session
        from prompt_toolkit.input import create_pipe_input
        from prompt_toolkit.output import DummyOutput

        from yvsai.ui import render, theme
        from yvsai.ui.screen import Screen, Transcript

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        pipe = self.enterContext(create_pipe_input())
        self.enterContext(create_app_session(input=pipe, output=DummyOutput()))
        self.render = render
        self.t = theme.get(theme.DEFAULT)
        self.tr = Transcript()
        self.screen = Screen(self.t, str(Path(tmp.name) / "h"), self.tr)
        prev = (render._width_hook, render._sink, render._transcript)
        self.addCleanup(render.set_transcript, prev[2])
        self.addCleanup(render.set_sink, prev[1])
        self.addCleanup(render.set_width_hook, prev[0])
        self.cols, self.rows_ = 120, 40
        self.screen.width = lambda: self.cols
        self.screen.height = lambda: self.rows_
        render.set_width_hook(self.screen.width)
        render.set_sink(self.tr)
        render.set_transcript(self.tr)
        render.end_batch()
        self.addCleanup(render.end_batch)
        render._prev_group = None
        # Drawn in the screen's own theme, as a session draws on screen
        self.t = self.screen.theme

    def frame(self):
        from prompt_toolkit.application.current import set_app
        from prompt_toolkit.layout.mouse_handlers import MouseHandlers
        from prompt_toolkit.layout.screen import Screen as PScreen
        from prompt_toolkit.layout.screen import WritePosition

        ps, mh = PScreen(), MouseHandlers()

        async def draw():
            with set_app(self.screen.app):
                self.screen.app.layout.container.write_to_screen(
                    ps,
                    mh,
                    WritePosition(0, 0, self.cols, self.rows_),
                    "",
                    False,
                    None,
                )

        asyncio.run(draw())
        return ps


class AFrameCostsWhatItShows(_Frame):
    """The layout asked the transcript how wide it would LIKE to be, on every
    frame."""

    def test_a_frame_does_not_format_the_whole_buffer(self):
        for i in range(3000):
            self.tr.write(f"row {i} " + "words " * 12 + "\n")
        control = self.screen.body.content
        calls = []
        real = control.text

        def counted():
            calls.append(1)
            return real()

        control.text = counted
        self.frame()
        self.assertEqual(calls, [], "a frame formatted the whole buffer")

    def test_the_transcript_still_takes_every_free_column(self):
        self.tr.write("short\n")
        self.frame()
        info = self.screen.body.render_info
        self.assertIsNotNone(info)
        self.assertEqual(info.window_width, self.cols)


ANSWER = (
    "Here is what I found after reading the code, and it is longer than "
    "one row so it has to wrap somewhere sensible at every width we try "
    "it at, which is the whole point.\n\n"
    "The `render.width()` call is **the** one that decides, and the "
    "*rest* follow it through every paragraph of the answer, wherever "
    "the window happens to be.\n\n"
    "- a bullet that goes on long enough to wrap onto a second row under "
    "its own words at seventy columns and beyond\n"
    "- short\n"
    "1. a numbered item that is long enough to wrap once the window is "
    "narrow, under its own number\n\n"
    "## A heading that is long enough to wrap when the window is narrow\n\n"
    "> a quote that is long enough to wrap as well when the window is "
    "narrowed to seventy columns or so\n\n"
    "See https://example.com/a/very/long/path/that/keeps/going/and/going/"
    "for/a/while/index.html for more about it.\n\n"
    "日本語の文章はとても長くて、幅が狭いときには折り返されるはずです。"
    "日本語の文章はとても長くて、幅が狭いときには折り返されるはずです。\n\n"
    "| name | value |\n|---|---|\n| alpha | 1 |\n| beta | 2 |\n\n"
    "```python\ndef f(x):\n    return x + 1  # a comment long enough to be"
    " cropped at a narrow window, surely, and then some more\n```\n\n"
    "```mermaid\ngraph TD\n  A[start] --> B[middle]\n  B --> C[end]\n```"
    "\n\n"
    "$$\\frac{a}{b} = \\sum_{i=1}^{n} x_i$$\n\n"
    "Supercalifragilistic_is_a_token_with_no_spaces_that_is_longer_than_"
    "any_row_we_will_ever_try_to_fit_it_in_at_all_whatever_the_width\n"
    "And a last line, which ends the answer."
)
ASKED = (
    "please read the whole module and tell me why the feed stays at the "
    "width it was opened at, because when I widen the window nothing "
    "moves and when I narrow it every row wraps onto two"
)


def _rows(tr) -> list[list[tuple[str, str]]]:
    """What a frame draws, row by row, adjacent runs of one style merged: the
    screen's own reading of the buffer, escapes included."""
    get, n = tr.rows()
    out = []
    for i in range(n):
        row: list[tuple[str, str]] = []
        for frag in get(i):
            style, text = frag[0], frag[1]
            if not text:
                continue
            if row and row[-1][0] == style:
                row[-1] = (style, row[-1][1] + text)
            else:
                row.append((style, text))
        out.append(row)
    return out


def _plain(rows) -> list[str]:
    return [
        "".join(t for s, t in r if "ZeroWidthEscape" not in s) for r in rows
    ]


class _Conversation(_Frame):
    """One conversation drawn into the screen's transcript, and the same one
    drawn afresh at another width into a transcript of its own."""

    def setUp(self):
        super().setUp()
        from unittest import mock

        self.enterContext(
            mock.patch.object(self.render, "_hms", lambda: "15:00:00")
        )

    def converse(self, chunk: int = 7) -> None:
        R, t = self.render, self.t
        R.user_line(ASKED, t)
        R.info("a note long enough to wrap: " + "the window moved " * 8, t)
        R.assistant_open(t)
        sw = R.StreamWriter(t)
        for i in range(0, len(ANSWER), chunk):
            sw.feed(ANSWER[i : i + chunk])
        sw.finish()
        R.w("\n")
        R.meta("1,204 tok · 17.2s · " + "a meta line that is cropped " * 5, t)

    def fresh(self, cols: int, times: int = 1, script=None):
        """The same conversation, drawn from nothing at `cols`."""
        from yvsai.ui.screen import Transcript

        R = self.render
        saved = (self.cols, R._sink, R._transcript)
        tr = Transcript()
        self.cols = cols
        R.set_sink(tr)
        R.set_transcript(tr)
        R.end_batch()
        R._prev_group = None
        try:
            for _ in range(times):
                (script or self.converse)()
        finally:
            self.cols = saved[0]
            R.set_sink(saved[1])
            R.set_transcript(saved[2])
        return tr

    def resize(self, cols: int) -> None:
        self.cols = cols
        self.screen._status_line()


class ATouchAboveTheSeamParsesItsOwnChunk(unittest.TestCase):
    """A resize's slices redraw lines above the view one range at a time, and a
    frame runs between two."""

    def build(self):
        from yvsai.ui.screen import Transcript

        tr = Transcript(max_lines=50000)
        for i in range(3000):
            tr.write(f"\x1b[1mline {i}\x1b[0m ab cd\n")
        return tr

    def every_row(self, tr):
        get, n = tr.rows()
        return [get(i) for i in range(n)]

    def parses(self, tr, act):
        from yvsai.ui import screen as S

        seen: list = []
        real = S._parse
        S._parse = lambda s: (seen.append(len(s)), real(s))[1]
        try:
            act()
            got = self.every_row(tr)
        finally:
            S._parse = real
        return len(seen), got

    def fresh(self, tr):
        from yvsai.ui.screen import Transcript

        again = Transcript(max_lines=50000)
        again.write("\n".join(tr.lines))
        return self.every_row(again)

    def test_one_line_drawn_again_reads_one_chunk(self):
        tr = self.build()
        self.every_row(tr)
        n, got = self.parses(
            tr, lambda: tr.replace_line(100, "\x1b[2mdrawn again\x1b[0m")
        )
        self.assertEqual(n, 1)
        self.assertEqual(got, self.fresh(tr))

    def test_a_line_left_mid_colour_reads_on_from_there(self):
        # A chunk is cut where the ANSI state is default
        tr = self.build()
        self.every_row(tr)
        last = tr._pfx_chunks[1].b - 1
        _n, got = self.parses(
            tr, lambda: tr.replace_line(last, "\x1b[31mopen")
        )
        self.assertEqual(got, self.fresh(tr))


class AConversationFollowsTheWindow(_Conversation):
    def setUp(self):
        super().setUp()
        self.converse()
        self.at_120 = _rows(self.tr)

    def assertDrawnAsAt(self, cols: int) -> None:
        want = _rows(self.fresh(cols))
        got = _rows(self.tr)
        if got != want:
            for i, (g, w) in enumerate(
                zip(_plain(got), _plain(want), strict=False)
            ):
                if g != w:
                    self.fail(f"row {i} at {cols}:\n got {g!r}\nwant {w!r}")
            for i, (g, w) in enumerate(zip(got, want, strict=False)):
                if g != w:
                    self.fail(
                        f"row {i} at {cols} styled:\n got {g!r}\nwant {w!r}"
                    )
            self.fail(
                f"{len(got)} rows at {cols}, a fresh drawing has {len(want)}"
            )

    def test_narrowed_it_is_what_a_fresh_drawing_at_70_is(self):
        self.resize(70)
        self.assertDrawnAsAt(70)

    def test_widened_again_it_is_what_one_at_140_is(self):
        self.resize(70)
        self.resize(140)
        self.assertDrawnAsAt(140)

    def test_back_where_it_began_it_is_byte_for_byte_what_it_was(self):
        before = list(self.tr.lines)
        self.resize(70)
        self.resize(120)
        self.assertEqual(_rows(self.tr), self.at_120)
        self.assertEqual(
            [ln for ln in self.tr.lines if ln != "\x00drop"],
            [ln for ln in before if ln != "\x00drop"],
        )

    def test_no_row_is_wider_than_the_window(self):
        from yvsai.ui.render import visible_len

        for cols in (70, 140, 52):
            self.resize(cols)
            wide = [r for r in _plain(_rows(self.tr)) if visible_len(r) > cols]
            self.assertEqual(wide, [], f"rows wider than {cols}")


class TheBannerFollowsToo(_Conversation):
    """The box was baked at boot because its three layouts are different
    heights; laid over the lines it owns, a height can change."""

    def paint(self) -> None:
        R = self.render
        rows = [("⎔ MODEL", "a model · 32k"), ("⌂ SCOPE", "here · ~/x")]
        R.flowing(lambda: R.banner(self.t, rows=rows, subtitle="1 model"))
        R.w("the first line after it\n")

    def test_each_width_draws_the_layout_that_fits_there(self):
        self.paint()
        for cols in (60, 140, 90, 120):
            self.resize(cols)
            want = _rows(self.fresh(cols, script=self.paint))
            self.assertEqual(_rows(self.tr), want, f"at {cols}")


class WhatLiesBelowNamesItsOwnLine(_Conversation):
    """A drawing's rows are laid over the lines it owns and nothing below moves
    (`Transcript._lay`): every anchor, remembered row and mark past a paragraph
    names the line it named before the window moved."""

    def test_a_fold_below_the_answer_is_still_on_its_own_row(self):
        self.converse()
        blk = self.tr.add_block("call", ["the body"], "the fold's own head")
        anchors = set(self.tr.blocks)
        sources = set(self.tr.sources)
        for cols in (70, 140, 52, 120):
            self.resize(cols)
            self.assertEqual(set(self.tr.blocks), anchors)
            self.assertEqual(set(self.tr.sources), sources)
            row = self.tr.row_of_line(blk.anchor)
            self.assertIs(self.tr.block_at_line(row), blk, f"at {cols}")
            self.assertEqual(
                _plain(_rows(self.tr))[row], "the fold's own head"
            )

    def test_what_a_command_hands_the_model_is_its_rows(self):
        from yvsai.ui.screen import live_rows

        self.converse()
        self.resize(52)
        text = "\n".join(live_rows(self.tr.lines))
        self.assertNotIn("\x00drop", text)
        self.assertIn("And a last line", text)


class AResizeWhileItStreams(_Conversation):
    def test_every_word_lands_in_order_at_the_new_width(self):
        R, t = self.render, self.t
        cut = ANSWER.index("wherever the window")
        R.user_line(ASKED, t)
        R.info("a note long enough to wrap: " + "the window moved " * 8, t)
        R.assistant_open(t)
        sw = R.StreamWriter(t)
        for i in range(0, cut, 7):
            sw.feed(ANSWER[i : min(cut, i + 7)])
        # Mid-paragraph: the open one has rows at 120 and goes on at
        # 70.
        self.resize(70)
        for i in range(cut, len(ANSWER), 7):
            sw.feed(ANSWER[i : i + 7])
        sw.finish()
        R.w("\n")
        R.meta("1,204 tok · 17.2s · " + "a meta line that is cropped " * 5, t)
        self.assertEqual(_rows(self.tr), _rows(self.fresh(70)))

    def test_at_every_point_it_could_be_moved(self):
        # The one point above is mid-paragraph; a window can move
        # inside an open fence, a table, a diagram or a formula as
        # well.
        R, t = self.render, self.t
        want = _rows(self.fresh(70))
        wrong = []
        for cut in range(0, len(ANSWER) + 1, 7):
            self.tr.clear()
            self.resize(120)
            R.end_batch()
            R._prev_group = None
            R.user_line(ASKED, t)
            R.info("a note long enough to wrap: " + "the window moved " * 8, t)
            R.assistant_open(t)
            sw = R.StreamWriter(t)
            for i in range(0, cut, 7):
                sw.feed(ANSWER[i : i + 7])
            self.resize(70)
            for i in range(cut, len(ANSWER), 7):
                sw.feed(ANSWER[i : i + 7])
            sw.finish()
            R.w("\n")
            R.meta(
                "1,204 tok · 17.2s · " + "a meta line that is cropped " * 5, t
            )
            if _rows(self.tr) != want:
                wrong.append((cut, ANSWER[max(0, cut - 12) : cut + 12]))
        self.assertEqual(wrong, [])


class TheFindBarReadsTheNewRows(_Conversation):
    """After a reflow the buffer is full of dropped lines and lines that hold
    several rows; the find bar's hits, its current one and where it scrolls to
    must be what they are over a fresh drawing."""

    def over(self, tr):
        from yvsai.ui.screen import Screen

        sc = Screen(self.t, str(Path(tempfile.mkdtemp()) / "h"), tr)
        sc.width = lambda: self.cols
        sc.height = lambda: self.rows_
        sc.app.timeoutlen = None
        return sc

    def found(self, sc):
        from tests.test_transcript_find import press

        press(sc, "c-f", "window")
        f = sc.find
        hits = [(h.row, h.c0, h.c1) for h in f.hits]
        press(sc, "enter", "enter")
        cur = f.hits[f.current]
        return hits, (cur.row, cur.c0), sc.body.vertical_scroll

    def check(self, cols: int) -> None:
        from yvsai.ui.screen import DROP

        for _ in range(3):
            self.converse()
        self.screen.app.timeoutlen = None
        self.resize(cols)
        got = self.found(self.screen)
        want = self.found(self.over(self.fresh(cols, times=3)))
        self.assertGreater(len(got[0]), 3)
        self.assertEqual(got, want)
        return DROP

    def test_narrowed_where_lines_hold_several_rows(self):
        self.check(70)
        self.assertTrue(any("\n" in ln for ln in self.tr.lines))

    def test_widened_where_lines_are_dropped(self):
        drop = self.check(140)
        self.assertIn(drop, self.tr.lines)


class ATrimUnderARedraw(_Conversation):
    """A trim from the front moves every index, and a drawing whose first line
    it took is dropped with it (`_shift_anchors`)."""

    def one(self) -> int:
        return len(_rows(self.fresh(70)))

    def test_what_is_left_after_trims_follows_the_window(self):
        self.tr.max_lines = 400
        for _ in range(8):
            self.converse()
        self.assertGreater(self.tr.cuts, 0, "nothing was trimmed")
        self.resize(70)
        n = self.one()
        self.assertEqual(_rows(self.tr)[-n:], _rows(self.fresh(70))[-n:])

    def test_slices_a_trim_lands_between_start_over(self):
        self.screen.REFLOW_SLICE = 40
        self.tr.max_lines = 400
        for _ in range(6):
            self.converse()
        loop = asyncio.new_event_loop()
        self.addCleanup(loop.close)
        app = self.screen.app
        app._is_running, app.loop = True, loop
        self.addCleanup(setattr, app, "_is_running", False)
        self.rows_ = 20
        self.cols = 70
        self.screen._reflow()
        self.assertIsNotNone(self.screen._owed)
        cuts = self.tr.cuts
        self.converse()  # written at 70, and it trims the front
        self.assertGreater(self.tr.cuts, cuts)

        async def settle():
            for _ in range(2000):
                if self.screen._owed is None:
                    return
                await asyncio.sleep(0)

        loop.run_until_complete(settle())
        self.assertIsNone(self.screen._owed)
        n = self.one()
        got = _rows(self.tr)
        self.assertEqual(got[-n:], _rows(self.fresh(70))[-n:])
        self.assertEqual(got[-2 * n : -n], _rows(self.fresh(70))[-n:])


class AScrolledViewStaysOnItsLine(_Conversation):
    def test_the_line_at_the_top_is_still_at_the_top(self):
        for _ in range(4):
            self.converse()
        self.tr.line_count()
        self.screen._follow = False
        top = 60
        self.screen.body.vertical_scroll = top
        line, _off = self.tr.line_at_row(top)
        self.assertGreater(line, 0)
        for cols in (70, 140):
            self.resize(cols)
            got, off = self.tr.line_at_row(self.screen.body.vertical_scroll)
            self.assertEqual(got, line, f"at {cols}")

    def test_following_the_end_still_follows_it(self):
        for _ in range(3):
            self.converse()
        self.resize(70)
        self.assertTrue(self.screen._follow)


class ADragIsDrawnOnce(_Conversation):
    """The edge only schedules; the drawing runs once the window has stayed one
    size for `REFLOW_SETTLE`."""

    def test_ten_sizes_in_a_drag_are_one_reflow(self):
        self.converse()
        loop = asyncio.new_event_loop()
        self.addCleanup(loop.close)
        app = self.screen.app
        app._is_running, app.loop = True, loop
        self.addCleanup(setattr, app, "_is_running", False)
        self.screen._status_line()  # the first frame's own edge
        before = self.screen.reflows

        async def drag():
            for cols in range(118, 68, -5):
                self.cols = cols
                self.screen._status_line()
                await asyncio.sleep(0.02)
            await asyncio.sleep(self.screen.REFLOW_SETTLE * 3)

        loop.run_until_complete(drag())
        self.assertEqual(self.screen.reflows - before, 1)
        self.assertIsNone(self.screen._reflow_at, "a timer left behind")
        self.assertIsNone(self.screen._owed, "a slice left owed")
        self.assertEqual(_rows(self.tr), _rows(self.fresh(73)))


class TheViewIsDrawnFirst(_Conversation):
    """At the cap every row is 1.3 s of drawing on the UI thread."""

    def test_the_end_now_and_the_top_a_slice_at_a_time(self):
        self.screen.REFLOW_SLICE = 40
        for _ in range(8):
            self.converse()
        loop = asyncio.new_event_loop()
        self.addCleanup(loop.close)
        app = self.screen.app
        app._is_running, app.loop = True, loop
        self.addCleanup(setattr, app, "_is_running", False)
        self.rows_ = 20
        self.cols = 70
        self.screen._reflow()
        owed = self.screen._owed
        self.assertIsNotNone(owed, "nothing was left for the slices")
        _cols, _cuts, lo, hi = owed
        self.assertGreater(lo, 0)
        want = _rows(self.fresh(70, times=8))
        got = _rows(self.tr)
        # The end is what a fresh drawing has, and the top is not yet.
        self.assertEqual(got[-30:], want[-30:])
        self.assertNotEqual(got[:30], want[:30])
        steps = 0

        async def settle():
            nonlocal steps
            while self.screen._owed is not None and steps < 500:
                steps += 1
                await asyncio.sleep(0)

        loop.run_until_complete(settle())
        self.assertIsNone(self.screen._owed)
        self.assertGreater(steps, 3, "it was not drawn a slice at a time")
        self.assertEqual(_rows(self.tr), want)


if __name__ == "__main__":
    unittest.main()
