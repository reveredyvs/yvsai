"""The rest of a line held back by a marker lands where the line was."""

from __future__ import annotations

import io
import re
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

_ANSI = re.compile(r"\x1b\[[0-9;]*m|\x1b\]8;[^\x07\x1b]*(?:\x07|\x1b\\)")

GOLD = (
    "Gold is at about $3,652 per troy ounce. That is Friday's "
    "(2026-11-27) close, up 2.41% on the day.\n"
    "The market is closed for the weekend."
)


def _tokens(text: str, how: str) -> list[str]:
    if how == "char":
        return list(text)
    # Roughly how a hosted model's deltas fall: a word and the space in
    # front of it, so a marker arrives at the head of a token.
    return re.findall(r"\s*\S+|\s+", text)


def draw(text: str, cols: int = 84, how: str = "word") -> list[str]:
    """The rows an answer draws, colour off, at a terminal `cols` wide."""
    from yvsai.ui import render, theme

    buf = io.StringIO()
    render.set_sink(buf)
    render.set_width_hook(lambda: cols)
    try:
        sw = render.StreamWriter(theme.get(theme.DEFAULT))
        for tok in _tokens(text, how):
            sw.feed(tok)
        sw.finish()
    finally:
        render.set_width_hook(None)
        render.set_sink(io.StringIO())
    return [_ANSI.sub("", ln).rstrip() for ln in buf.getvalue().splitlines()]


class ADollarDoesNotBreakTheLine(unittest.TestCase):
    """Each case against its own control: the sentence with `$` as `£`, which
    is one cell, no marker and no math."""

    def same_as_plain(self, text: str, **kw) -> list[str]:
        got = draw(text, **kw)
        want = [
            ln.replace("£", "$") for ln in draw(text.replace("$", "£"), **kw)
        ]
        self.assertEqual(got, want, "\n".join(got))
        return got

    def test_a_long_sentence_at_eighty_four_columns(self):
        for how in ("char", "word"):
            with self.subTest(how=how):
                rows = self.same_as_plain(GOLD, how=how)
                self.assertTrue(
                    rows[0].startswith("Gold is at about $3,652 per troy"),
                    rows,
                )

    def test_the_last_line_with_no_newline(self):
        text = "The market is closed. " + GOLD.replace("\n", " ")
        self.same_as_plain(text)

    def test_cents(self):
        self.same_as_plain(
            "The other page had it a little higher, at $3,652.33 an "
            "ounce, but gave no clock time for the close at all."
        )

    def test_a_range_and_two_prices_on_one_line(self):
        rows = self.same_as_plain(
            "I'd use about $3,652–3,654, and JM Bullion's $3,667.48 is "
            "the outlier at roughly four tenths of a percent higher."
        )
        self.assertIn("$3,652–3,654", "\n".join(rows))

    def test_a_shell_variable_in_prose(self):
        rows = self.same_as_plain(
            "Put the file somewhere under $HOME/.config before you start, "
            "then run the tool again from whichever directory you like."
        )
        self.assertIn("$HOME/.config", "\n".join(rows))

    def test_at_one_hundred_and_twenty_columns(self):
        self.same_as_plain(GOLD + " " + GOLD, cols=120)


class MathIsStillDrawn(unittest.TestCase):
    def test_an_inline_formula_converts_and_wraps_in_place(self):
        text = (
            "The area of a square whose side is x is $x^2$, which is why "
            "doubling the side of a square quadruples the area it covers."
        )
        got = draw(text)
        joined = "\n".join(got)
        self.assertIn("x²", joined)
        self.assertNotIn("$", joined)
        want = draw(text.replace("$x^2$", "x²"))
        self.assertEqual(got, want, joined)


class AnyMarkerIsHeldTheSameWay(unittest.TestCase):
    def test_a_code_span_after_streamed_words(self):
        text = (
            "Most of the time the setting you want is `reasoning_format` "
            "and the value it should hold is none for this local model."
        )
        got = draw(text)
        want = draw(text.replace("`", ""))
        self.assertEqual(got, want, "\n".join(got))

    def test_a_short_first_word_keeps_its_space(self):
        """The first row of an answer has no indent, and the held rest compared
        the column with the indent to decide on a space."""
        got = draw("So `x` passes and nothing else does.")
        self.assertEqual(got[0], "So x passes and nothing else does.", got)

    def test_a_held_price_after_a_short_first_word(self):
        got = draw("At $3,652 it closed.")
        self.assertEqual(got[0], "At $3,652 it closed.", got)


if __name__ == "__main__":
    unittest.main()


def draw_into_transcript(text: str, cols: int = 84) -> list[str]:
    """The rows a real Transcript holds: a table's rows go through `_put_rows`,
    which writes differently when the sink is one."""
    from yvsai.ui import render, theme
    from yvsai.ui.screen import Transcript

    tr = Transcript()
    render.set_transcript(tr)
    render.set_sink(tr)
    render.set_width_hook(lambda: cols)
    try:
        sw = render.StreamWriter(theme.get(theme.DEFAULT))
        for tok in _tokens(text, "word"):
            sw.feed(tok)
        sw.finish()
    finally:
        render.set_width_hook(None)
        render.set_transcript(None)
        render.set_sink(io.StringIO())
    return [_ANSI.sub("", ln).rstrip() for ln in tr.lines]


TABLE = "| Source | Price |\n|---|---|\n| goldprice.com | $3,652.33 |\n"


class ATableKeepsTheBlankAboveIt(unittest.TestCase):
    """There is none: the stored answer has the rule row and the first data row
    on consecutive lines, the transcript has them on consecutive rows, and the
    screenshot's rows sit at an even 22-pixel pitch."""

    def test_the_blank_above_a_table_is_drawn(self):
        for rows in (
            draw(f"The two sources differ by about $15:\n\n{TABLE}\nNext."),
            draw_into_transcript(
                f"The two sources differ by about $15:\n\n{TABLE}\nNext."
            ),
        ):
            at = next(i for i, r in enumerate(rows) if "Source" in r)
            self.assertEqual(rows[at - 1], "", rows)
            self.assertIn("about $15:", rows[at - 2], rows)
            # And the table itself is contiguous: header, rule,
            # row.
            self.assertTrue(set(rows[at + 1].strip()) == {"─"}, rows)
            self.assertIn("goldprice.com", rows[at + 2], rows)

    def test_an_answer_that_opens_with_a_table_has_no_blank(self):
        rows = draw_into_transcript(TABLE + "\nNext.")
        self.assertIn("Source", rows[0], rows)

    def test_three_blank_lines_are_one(self):
        rows = draw_into_transcript(f"Para.\n\n\n\n{TABLE}")
        self.assertEqual(rows[:3], ["Para.", "", rows[2]], rows)
        self.assertIn("Source", rows[2], rows)

    def test_no_blank_in_the_source_adds_none(self):
        rows = draw_into_transcript(f"Para.\n{TABLE}")
        self.assertIn("Source", rows[1], rows)


class WideGlyphsAreMeasuredInCells(unittest.TestCase):
    """`_place` measures a word in cells."""

    def widest(self, text: str, cols: int) -> int:
        from yvsai.ui.render import visible_len

        return max(visible_len(r) for r in draw(text, cols=cols, how="char"))

    def test_a_paragraph_of_words(self):
        text = " ".join(["金价", "今天", "上涨", "百分之二", "市场"] * 12)
        for cols in (40, 80):
            with self.subTest(cols=cols):
                self.assertLessEqual(self.widest(text, cols), cols - 2)

    def test_one_long_token(self):
        text = "见 " + "金价今天上涨" * 12 + " 了"
        for cols in (40, 80):
            with self.subTest(cols=cols):
                self.assertLessEqual(self.widest(text, cols), cols - 2)
