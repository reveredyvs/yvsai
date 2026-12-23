"""Code, tables and a sparkline in an answer."""

from __future__ import annotations

import re
import time
import unittest

from tests import SLACK
from yvsai.ui import caps, codeblock, render, theme

ANSI = re.compile(r"\x1b\[[0-9;]*m")


class _Answer(unittest.TestCase):
    def setUp(self):
        from prompt_toolkit.application import create_app_session
        from prompt_toolkit.input import create_pipe_input
        from prompt_toolkit.output import DummyOutput

        from yvsai.ui.screen import Transcript

        pipe = self.enterContext(create_pipe_input())
        self.enterContext(create_app_session(input=pipe, output=DummyOutput()))
        self.t = theme.get(theme.DEFAULT)
        self.tr = Transcript()
        self.cols = 80
        prev = (render._width_hook, render._sink, render._transcript)
        self.addCleanup(render.set_transcript, prev[2])
        self.addCleanup(render.set_sink, prev[1])
        self.addCleanup(render.set_width_hook, prev[0])
        self.addCleanup(setattr, render, "_console", render._console)
        render._console = None
        render.set_width_hook(lambda: self.cols)
        render.set_sink(self.tr)
        render.set_transcript(self.tr)
        render._prev_group = None

    def say(self, text: str) -> None:
        sw = render.StreamWriter(self.t)
        sw.feed(text)
        sw.finish()

    def screen(self) -> list[str]:
        with self.tr._lock:
            rows = self.tr._rows(0, len(self.tr.lines))
        out = [ANSI.sub("", r) for r in "\n".join(rows).split("\n")]
        while out and not out[-1].strip():
            out.pop()
        return out

    def resize(self, cols: int) -> None:
        self.cols = cols
        render.resized()
        self.tr.rebake(
            render.width(),
            lambda row, w: render.rebake_row(row, self.t, w),
            lambda src, w, kind: render.rebake_body(src, self.t, w, kind),
        )


CODE = (
    "```python roster.py:210\n"
    "def claim(path: Path, row: bytes) -> bool:\n"
    "    fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)\n"
    "```\n"
)


class TheFrame(_Answer):
    def test_the_cap_names_the_language_and_the_place(self):
        self.say(CODE)
        rows = self.screen()
        cap = next(r for r in rows if "◤" in r)
        self.assertIn("python · roster.py:210", cap)
        self.assertTrue(cap.rstrip().endswith("◥"), cap)
        self.assertTrue(
            any("◣" in r and r.rstrip().endswith("◢") for r in rows)
        )

    def test_the_gutter_carries_the_files_numbers(self):
        self.say(CODE)
        rows = self.screen()
        self.assertTrue(
            any(r.strip().startswith("210 │ def claim") for r in rows), rows
        )
        self.assertTrue(
            any(r.strip().startswith("211 │     fd = os.open") for r in rows)
        )

    def test_with_no_place_the_numbers_start_at_one(self):
        self.say("```python\nx = 1\ny = 2\n```\n")
        rows = self.screen()
        self.assertTrue(any(r.strip().startswith("1 │ x = 1") for r in rows))
        cap = next(r for r in rows if "◤" in r)
        self.assertIn("python", cap)

    def test_the_info_string_forms(self):
        for info, lang, label in (
            ("python", "python", "python"),
            ("python roster.py:210", "python", "python · roster.py:210"),
            ("roster.py:210", "python", "python · roster.py:210"),
            ("python:roster.py:210", "python", "python · roster.py:210"),
            ("rust src/main.rs", "rust", "rust · src/main.rs"),
            ("", "text", "text"),
        ):
            with self.subTest(info=info):
                got = codeblock.parse_info(info)
                self.assertEqual((got.lang, got.label), (lang, label))
        self.assertEqual(
            codeblock.parse_info("python roster.py:210").first, 210
        )

    def test_a_named_place_keeps_its_colours(self):
        """The whole info string was the lexer's name, so this lost them."""
        h = self.t.syn_kw.lstrip("#")
        kw = ";".join(str(int(h[i : i + 2], 16)) for i in (0, 2, 4))
        self.say(CODE)
        self.assertIn(kw, "\n".join(self.tr.lines))

    def test_a_long_line_is_cropped_and_never_wraps(self):
        self.say("```python\nx = '" + "a" * 300 + "'\n```\n")
        for r in self.screen():
            self.assertLessEqual(render.visible_len(r), render.width())

    def test_wide_glyphs_are_measured_in_cells(self):
        self.say("```text\n" + "漢" * 100 + "\n```\n")
        for r in self.screen():
            self.assertLessEqual(render.visible_len(r), render.width())

    def test_narrowed_then_widened_the_row_comes_back_whole(self):
        long = "x = '" + "abcdefghij" * 9 + "'"
        self.say(f"```python\n{long}\n```\n")
        self.resize(50)
        for r in self.screen():
            self.assertLessEqual(render.visible_len(r), render.width())
        self.resize(140)
        text = "\n".join(self.screen())
        self.assertIn("abcdefghij" * 9, text)
        cap = next(r for r in self.screen() if "◤" in r)
        self.assertEqual(render.visible_len(cap), render.width())

    def test_the_text_cannot_reach_the_terminal_as_an_escape(self):
        self.say("```text\na\x1b]52;c;aGk=\x07b \x01c\x02\n```\n")
        joined = "\n".join(self.tr.lines)
        self.assertNotIn("\x1b]", joined)
        self.assertNotIn("\x01", joined)
        self.assertNotIn("\x07", joined)


TABLE = (
    "| run | before | after | time |\n"
    "|---|:---:|---|---:|\n"
    "| 1 | failed | passed | 6.4s |\n"
    "| 10 | ok | passed | 12.10s |\n"
)


class TheTable(_Answer):
    def rows(self):
        return [r for r in self.screen() if r.strip()]

    def test_a_header_a_rule_and_aligned_columns(self):
        self.say(TABLE)
        head, rule, one, ten = self.rows()
        self.assertIn("before", head)
        self.assertTrue(set(rule.strip()) <= {"─"}, rule)
        self.assertEqual(len(rule.rstrip()), len(ten.rstrip()))
        # Left (`---`): the starts line up.
        self.assertEqual(one.index("1"), ten.index("10"))
        # Right (`---:`): the ends line up.
        self.assertEqual(len(one.rstrip()), len(ten.rstrip()))
        # Centred (`:---:`): `ok` sits in the middle of `failed`'s
        # room.
        self.assertEqual(ten.index("ok"), one.index("failed") + 2)

    def test_the_header_is_the_label_colour_in_bold(self):
        self.say(TABLE)
        h = self.t.label.lstrip("#")
        rgb = ";".join(str(int(h[i : i + 2], 16)) for i in (0, 2, 4))
        head = next(ln for ln in self.tr.lines if "before" in ln)
        self.assertRegex(head, r"\x1b\[1;38;2;" + rgb)

    def test_no_box(self):
        self.say(TABLE)
        text = "\n".join(self.screen())
        for ch in "│┃┌┐└┘╭╮╰╯|":
            self.assertNotIn(ch, text)

    def test_a_long_cell_is_cropped_not_folded(self):
        self.say("| a | b |\n|---|---|\n| x | " + "y" * 200 + " |\n")
        rows = [r for r in self.screen() if r.strip()]
        self.assertEqual(len(rows), 3, rows)
        for r in rows:
            self.assertLessEqual(render.visible_len(r), render.width())

    def test_a_row_wider_than_its_header_costs_nothing(self):
        lines = ["|a|b|", "|---|---|"] + ["|y|"] * 200
        lines.append("|" + "z|" * 2000)
        t0 = time.thread_time()
        rows = codeblock.table_rows(lines, self.t, "  ")
        self.assertLess(time.thread_time() - t0, 0.2 * SLACK)
        self.assertEqual(len(rows), 2 + 201)

    def test_a_header_of_thousands_of_cells_costs_nothing(self):
        lines = ["|" + "h|" * 3000, "|---|"] + ["|y|"] * 20
        t0 = time.thread_time()
        codeblock.table_rows(lines, self.t, "  ")
        self.assertLess(time.thread_time() - t0, 0.2 * SLACK)

    def test_a_cell_past_the_header_is_dropped_and_a_short_row_padded(self):
        """The control, as GFM reads a table."""
        self.say("| a | b |\n|---|---|\n| 1 | 2 | 3 |\n| 4 |\n")
        text = "\n".join(self.screen())
        self.assertIn("1   2", text)
        self.assertNotIn("3", text)
        self.assertIn("4", text)

    def test_widened_the_cell_comes_back(self):
        self.say("| a | b |\n|---|---|\n| x | " + "y" * 120 + " |\n")
        self.resize(200)
        self.assertIn("y" * 120, "\n".join(self.screen()))


class EveryRowIsRememberedWhereItLanded(_Answer):
    """`_put_rows` took `mark()` before the write."""

    def registered(self):
        with self.tr._lock:
            return {
                i: render.rebake_row(r, self.t, render.width())
                for i, r in self.tr.sources.items()
            }, list(self.tr.lines)

    def test_an_answer_that_opens_with_a_fence_keeps_its_frame(self):
        render.assistant_open(self.t)
        self.say(CODE)
        rows = [r for r in self.screen() if "│" in r or "◤" in r or "◣" in r]
        top, bottom = rows[0], rows[-1]
        self.assertEqual(top.index("◤"), bottom.index("◣"), rows)
        self.assertEqual(len(top.rstrip()), len(bottom.rstrip()), rows)
        drawn, lines = self.registered()
        self.assertEqual(len(drawn), 4)
        for i, line in drawn.items():
            self.assertEqual(lines[i], line)
        self.resize(50)
        for r in self.screen():
            self.assertLessEqual(len(r.rstrip()), 50, r)

    def test_a_trim_inside_the_rows_moves_nothing(self):
        self.tr.max_lines = 10
        self.tr.TRIM = 4
        for k in range(8):
            render.line(f"filler {k}")
        self.say("| a | b |\n|---|---|\n" + "| x | y |\n" * 6)
        drawn, lines = self.registered()
        self.assertTrue(drawn)
        for i, line in drawn.items():
            self.assertEqual(lines[i], line, i)


class TheSparkline(_Answer):
    def test_numbers_are_a_line_of_bars_with_a_caption(self):
        self.say("```spark test time\n6.4s 6.1s 6.2s 9.8s 5.9s\n```\n")
        (row,) = [r for r in self.screen() if r.strip()]
        self.assertIn("test time", row)
        bars = re.search(f"[{codeblock.LEVELS}]+", row).group(0)
        self.assertEqual(len(bars), 5)
        self.assertEqual(bars[3], "█")
        self.assertEqual(bars[4], "▁")
        self.assertIn("min 5.9s", row)
        self.assertIn("median 6.2s", row)
        self.assertIn("max 9.8s", row)

    def test_commas_and_lines_both_separate(self):
        self.say("```spark\n1, 2\n3\n```\n")
        (row,) = [r for r in self.screen() if r.strip()]
        self.assertEqual(
            len(re.search(f"[{codeblock.LEVELS}]+", row).group(0)), 3
        )

    def test_anything_but_plain_numbers_is_a_code_block(self):
        for body in ("1 2 nan", "1 2 three", "1s 2ms", "inf 1"):
            with self.subTest(body=body):
                self.tr.clear()
                self.say(f"```spark\n{body}\n```\n")
                self.assertTrue(any("◤" in r for r in self.screen()))

    def test_a_flat_series_draws_flat(self):
        self.say("```spark\n3 3 3\n```\n")
        (row,) = [r for r in self.screen() if r.strip()]
        self.assertIn("▁▁▁", row)

    def test_too_many_to_fit_keeps_the_latest_and_says_so(self):
        values = " ".join(str(i) for i in range(400))
        self.say(f"```spark\n{values}\n```\n")
        (row,) = [r for r in self.screen() if r.strip()]
        self.assertLessEqual(render.visible_len(row), render.width())
        self.assertIn("of 400", row)
        self.assertIn("max 399", row)

    def test_the_bars_have_ascii_forms(self):
        marks = {u for u, _a in caps.MARKS.values()}
        for ch in codeblock.LEVELS + "↺":
            self.assertIn(ch, marks)


class InABufferOfItsOwn(_Answer):
    """A view run through `commands.capture` writes into its own buffer with
    the transcript still attached; nothing of it is registered there, or a
    resize would draw its rows over the conversation."""

    def test_nothing_is_remembered_against_the_transcript(self):
        import io

        self.say("before\n")
        n, sources = len(self.tr.lines), dict(self.tr.sources)
        render.set_sink(io.StringIO())
        try:
            self.say(
                "```python\nx = 1\n```\n\n| a | b |\n|---|---|\n| 1 | 2 |\n"
            )
        finally:
            render.set_sink(self.tr)
        self.assertEqual(len(self.tr.lines), n)
        self.assertEqual(self.tr.sources, sources)


class TheRebake(_Answer):
    def test_two_thousand_rows_redraw_inside_a_frame_budget(self):
        import time

        body = "\n".join(f"x_{i} = compute({i}, 'value')" for i in range(2000))
        self.say(f"```python\n{body}\n```\n")
        t0 = time.perf_counter()
        self.resize(120)
        took = time.perf_counter() - t0
        self.assertLess(took, 2.0, took)


class TheCrop(unittest.TestCase):
    def test_a_wide_glyph_at_the_edge_is_left_out(self):
        self.assertEqual(render.visible_len(render._crop_ansi("ab漢", 3)), 2)


if __name__ == "__main__":
    unittest.main()


SGR = re.compile(r"\x1b\[[0-9;]*m")


class NothingDrawnEndsTheReply(_Answer):
    """A fault anywhere in drawing an answer costs that line's drawing, never
    the rest of the reply."""

    def test_a_fence_that_raises_is_its_text(self):
        from unittest import mock

        with mock.patch.object(
            render, "code_block", side_effect=RuntimeError("boom")
        ):
            self.say("```python\nx = 1\n```\nafter it\n")
        text = "\n".join(self.screen())
        self.assertIn("x = 1", text)
        self.assertIn("after it", text)

    def test_a_word_that_raises_is_its_text(self):
        from unittest import mock

        real = render.StreamWriter._w_word

        def boom(self, piece, at, where):
            if "bad" in piece:
                raise RuntimeError("boom")
            return real(self, piece, at, where)

        with mock.patch.object(render.StreamWriter, "_w_word", boom):
            self.say("one bad word here\nand the next line\n")
        text = "\n".join(self.screen())
        self.assertIn("word here", text)
        self.assertIn("and the next line", text)

    def test_finish_that_raises_returns_the_answer(self):
        from unittest import mock

        sw = render.StreamWriter(self.t)
        sw.feed("```python\nx = 1\n")
        with mock.patch.object(
            render, "code_block", side_effect=RuntimeError("boom")
        ):
            self.assertEqual(sw.finish(), "```python\nx = 1\n")
        self.assertIn("x = 1", "\n".join(self.screen()))


class AFenceIsTheModelsText(_Answer):
    """A fence's info string and its body are the model's, so nothing in them
    reaches the terminal as a sequence, and nothing in them can stop the answer
    being drawn."""

    def rows(self) -> list[str]:
        with self.tr._lock:
            return "\n".join(self.tr._rows(0, len(self.tr.lines))).split("\n")

    def assertNoSequence(self, rows):
        for r in rows:
            bare = SGR.sub("", r)
            with self.subTest(row=bare):
                self.assertNotIn("\x1b", bare)
                self.assertNotIn("\x07", bare)
                self.assertFalse(any("\x80" <= c <= "\x9f" for c in bare))

    def test_an_osc_in_the_info_string_reaches_no_row(self):
        render.code_block(
            "x = 1\n", "python \x1b]0;pwn\x07roster.py:2", self.t
        )
        rows = self.rows()
        self.assertNoSequence(rows)
        self.assertIn("python · roster.py:2", "\n".join(rows))

    def test_a_c1_control_in_the_info_string_reaches_no_row(self):
        render.code_block("x = 1\n", "python\x9b2Jroster.py:2", self.t)
        self.assertNoSequence(self.rows())

    def test_the_cap_is_clean_after_a_resize(self):
        render.code_block("x = 1\n", "\x1b]0;pwn\x07roster.py:2", self.t)
        self.resize(60)
        self.assertNoSequence(self.rows())

    def test_a_label_built_by_hand_is_cleaned_where_it_is_drawn(self):
        cap = codeblock.Cap("", "python \x1b]0;pwn\x07 x.py")
        self.assertNoSequence([codeblock.draw(cap, self.t, 60)])

    def test_a_line_number_too_long_to_read_ends_nothing(self):
        """`int()` refuses past 4,300 digits, and the raise went up through the
        closing fence and `feed` into the client, which read it as the stream
        ending."""
        self.say(f"```a.py:{'9' * 4301}\nx = 1\n```\nafter it\n")
        text = "\n".join(self.screen())
        self.assertIn("x = 1", text)
        self.assertIn("after it", text)

    def test_a_long_info_string_is_read_quickly(self):
        """`_PLACE` backtracks quadratically on `a/a/…`: 2.7 s a match on 16
        KB, three matches a fence, the GIL held."""
        import time

        t0 = time.thread_time()
        info = codeblock.parse_info("a/" * 8000 + ":x")
        self.assertLess(time.thread_time() - t0, 0.2 * SLACK)
        self.assertEqual(info.first, 1)

    def test_a_place_and_its_line_are_still_read(self):
        """The control."""
        info = codeblock.parse_info("python roster.py:210")
        self.assertEqual((info.lang, info.first), ("python", 210))

    def test_huge_numbers_draw_without_raising(self):
        huge = "9" * 400
        for body in (
            f"{huge} {huge} 1",
            f"{huge} 0.000001 1",
            f"-{'9' * 309} {'9' * 309}",
            "1" + "0" * 308 + " " + "1" + "0" * 308,
        ):
            with self.subTest(body=body[:20]):
                self.tr.clear()
                render.code_block(body + "\n", "spark", self.t)
                self.assertTrue(any(r.strip() for r in self.screen()))

    def test_a_spark_that_cannot_draw_is_its_code_block(self):
        render.code_block(f"{'9' * 400} 1\n", "spark", self.t)
        self.assertTrue(any("◤" in r for r in self.screen()))

    def test_ordinary_numbers_are_still_a_sparkline(self):
        """The control."""
        render.code_block("1 5 3\n", "spark", self.t)
        self.assertFalse(any("◤" in r for r in self.screen()))

    def test_a_raise_on_the_first_drawing_is_the_code_block(self):
        """The guard behind the finiteness check, for a case it misses."""
        from unittest import mock

        with mock.patch.object(codeblock, "_spark", side_effect=ValueError):
            render.code_block("1 5 3\n", "spark", self.t)
        self.assertTrue(any("◤" in r for r in self.screen()))

    def test_a_raise_at_a_later_width_keeps_the_row(self):
        from unittest import mock

        render.code_block("1 5 3\n", "spark", self.t)
        with mock.patch.object(codeblock, "_spark", side_effect=ValueError):
            self.resize(60)
        (row,) = [r for r in self.screen() if r.strip()]
        self.assertIn("1 5 3", row)
