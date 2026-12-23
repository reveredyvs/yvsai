"""A styled word longer than the line is broken at the width."""

from __future__ import annotations

import io
import re
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

LONG = "a" * 130
URL = "https://ex.com/" + "p" * 120
CJK = "漢" * 70


def _theme():
    from yvsai.ui import theme

    return theme.get(theme.DEFAULT)


def _accent() -> str:
    from yvsai.ui import render

    return render._ansi(_theme().accent)


def _stream(text: str, cols: int, how: str = "char") -> list[str]:
    from yvsai.ui import render

    buf = io.StringIO()
    render.set_sink(buf)
    render.set_width_hook(lambda: cols)
    try:
        sw = render.StreamWriter(_theme())
        toks = list(text) if how == "char" else re.findall(r"\s*\S+|\s+", text)
        for tok in toks:
            sw.feed(tok)
        sw.finish()
    finally:
        render.set_width_hook(None)
        render.set_sink(io.StringIO())
    return buf.getvalue().split("\n")


def _panel(text: str, cols: int) -> list[str]:
    from yvsai.ui import render

    return render.markdown_rows(text, _theme(), cols)


class Pieces:
    """The rows holding `token`, each checked as one drawn alone."""

    def assertBroken(self, rows, token, sgr, cols, indent=""):
        from yvsai.ui import render

        vis = [render._ANSI.sub("", r) for r in rows]
        for r, v in zip(rows, vis, strict=True):
            self.assertNotIn("\x1b", v, repr(r))
            self.assertLessEqual(render.visible_len(r), cols, repr(r))
        # A word too long for any row opens a row of its own
        cut = [
            i for i, v in enumerate(vis) if v.strip() and v.strip() in token
        ]
        self.assertTrue(cut, "\n".join(vis))
        self.assertEqual(cut, list(range(cut[0], cut[-1] + 1)), vis)
        joined = "".join(vis[i].strip() for i in cut)
        self.assertTrue(token.startswith(joined), (token, joined))
        tail = cut[-1] + 1
        self.assertLess(tail, len(rows), "\n".join(vis))
        self.assertTrue(
            vis[tail].strip().startswith(token[len(joined) :]),
            "the rest is not on the next row:\n" + "\n".join(vis),
        )
        for i in cut + [tail]:
            row, first = rows[i], vis[i].strip()[0]
            self.assertIn(sgr + first, row, f"row {i} not styled: {row!r}")
            if i != cut[0]:
                self.assertTrue(vis[i].startswith(indent), repr(vis[i]))
        for i in cut:
            self.assertTrue(
                rows[i].rstrip().endswith(render.RESET),
                f"row {i}: {rows[i]!r}",
            )


class ThroughTheStream(Pieces, unittest.TestCase):
    """A line holding a span is held back and placed word by word at its
    newline; a bullet is wrapped by `wrap_rendered`."""

    def check(self, text, token, sgr, how="char"):
        for cols in (60, 80):
            with self.subTest(cols=cols, how=how):
                rows = _stream(text, cols, how)
                self.assertBroken(rows, token, sgr, cols - 2, indent="  ")

    def test_a_long_code_span(self):
        for how in ("char", "word"):
            self.check(f"Run `{LONG}` first.\n", LONG, _accent(), how)

    def test_a_long_bold_word(self):
        from yvsai.ui import render

        self.check(f"See **{LONG}** here.\n", LONG, render.BOLD)

    def test_a_code_span_of_wide_glyphs(self):
        self.check(f"Name `{CJK}` ok.\n", CJK, _accent())

    def test_a_long_address_in_a_markdown_link(self):
        from yvsai.ui import render

        self.check(f"See [docs]({URL}) ok.\n", URL, render.DIM)

    def test_the_style_is_carried_from_an_earlier_word(self):
        self.check(f"Try `curl -H x {URL}` now.\n", URL, _accent())

    def test_a_line_that_opens_with_the_span(self):
        """Nothing was streamed before the marker, so the line is drawn whole
        by `_emit_line`, through `wrap_rendered`."""
        self.check(f"`{LONG}` first.\n", LONG, _accent())

    def test_a_bullet(self):
        self.check(f"- run `{LONG}` now\n", LONG, _accent())

    def test_a_bullet_carries_the_style_from_an_earlier_word(self):
        self.check(f"- try `curl -H x {URL}` now\n", URL, _accent())


class ThroughThePanel(Pieces, unittest.TestCase):
    def check(self, text, token, sgr):
        for cols in (60, 80):
            with self.subTest(cols=cols):
                self.assertBroken(_panel(text, cols), token, sgr, cols)

    def test_a_long_code_span(self):
        self.check(f"Run `{LONG}` first.", LONG, _accent())

    def test_a_long_bold_word(self):
        from yvsai.ui import render

        self.check(f"See **{LONG}** here.", LONG, render.BOLD)

    def test_a_code_span_of_wide_glyphs(self):
        self.check(f"Name `{CJK}` ok.", CJK, _accent())

    def test_the_style_is_carried_from_an_earlier_word(self):
        self.check(f"- try `curl -H x {URL}` now", URL, _accent())


class ASpanWrappedAtASpace(unittest.TestCase):
    """The same rule at an ordinary wrap: a row `wrap_rendered` makes opens
    with the style in force where it starts."""

    PHRASE = "**" + " ".join(["word"] * 30) + "**"

    def test_every_row_of_the_phrase_is_bold(self):
        from yvsai.ui import render

        for cols in (40, 60):
            with self.subTest(cols=cols):
                rows = _panel(self.PHRASE, cols)
                self.assertGreater(len(rows), 1)
                for r in rows:
                    # Opens bold, after the colour strong
                    # now carries.
                    lead = re.match(r"(?:\x1b\[[0-9;]*m)*", r).group(0)
                    self.assertIn(render.BOLD, lead, repr(r))

    def test_a_streamed_bullet(self):
        from yvsai.ui import render

        rows = [
            r for r in _stream("- " + self.PHRASE + "\n", 40) if "word" in r
        ]
        self.assertGreater(len(rows), 1)
        for r in rows:
            self.assertIn(render.BOLD + "word", r, repr(r))

    def test_a_held_prose_line(self):
        """Each row now ends plain and the next opens the strike after its
        indent."""
        from yvsai.ui import render

        strike = "\x1b[9m"
        text = "Run x then ~~" + " ".join(["gone"] * 30) + "~~ done.\n"
        for cols in (40, 60):
            for how in ("char", "word"):
                with self.subTest(cols=cols, how=how):
                    rows = [r for r in _stream(text, cols, how) if "gone" in r]
                    self.assertGreater(len(rows), 2, rows)
                    for r in rows[:-1]:
                        self.assertTrue(r.endswith(render.RESET), repr(r))
                    for r in rows[1:]:
                        self.assertTrue(
                            r.startswith("  " + strike + "gone"), repr(r)
                        )

    def test_plain_text_gains_no_escape(self):
        from yvsai.ui import render

        text = " ".join(["plain"] * 40) + " " + "x" * 100
        for r in render.wrap_rendered(text, 30):
            self.assertNotIn("\x1b", r)


class TheCutter(unittest.TestCase):
    def cut(self, word, cells):
        """The row a cut leaves, and the next row as it is drawn."""
        from yvsai.ui import render

        head, rest, now = render._split_styled(word, cells)
        return head, render._opening(now) + rest

    def test_an_escape_is_never_cut(self):
        from yvsai.ui import render

        word = render.BOLD + "abc" + render.ITAL + "def" + render.RESET
        for n in range(1, 6):
            with self.subTest(n=n):
                head, rest = self.cut(word, n)
                for part in (head, rest):
                    self.assertNotIn("\x1b", render._ANSI.sub("", part))
                self.assertEqual(
                    render._ANSI.sub("", head) + render._ANSI.sub("", rest),
                    "abcdef",
                )

    def test_a_link_open_at_the_cut_is_closed_and_opened_again(self):
        from yvsai.ui import render

        osc = "\x1b]8;;https://ex.com/x\x1b\\"
        word = osc + "abcdef" + "\x1b]8;;\x1b\\"
        head, rest = self.cut(word, 3)
        self.assertTrue(head.startswith(osc))
        self.assertIn("\x1b]8;;\x1b\\", head)
        self.assertTrue(rest.startswith(osc), repr(rest))
        self.assertEqual(render._ANSI.sub("", rest), "def")

    def test_a_token_rides_with_the_glyph_after_it(self):
        word = "\x01a\x02a\x01b\x02b\x01c\x02c"
        head, rest = self.cut(word, 2)
        self.assertEqual(head, "\x01a\x02a\x01b\x02b")
        self.assertEqual(rest, "\x01c\x02c")

    def test_a_wide_glyph_moves_whole(self):
        from yvsai.ui import render

        head, rest = self.cut("a漢b", 2)
        self.assertEqual((head, rest), ("a", "漢b"))
        self.assertEqual(render.visible_len(head), 1)

    def test_a_piece_holds_one_glyph_at_least(self):
        head, rest = self.cut("漢字", 1)
        self.assertEqual((head, rest), ("漢", "字"))


if __name__ == "__main__":
    unittest.main()
