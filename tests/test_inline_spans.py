"""A styled span before a link is drawn, not printed as its escape."""

from __future__ import annotations

import io
import re
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

URL = "https://ex.com/p"

# The opener, its source and the word it styles, in pass order.
SPANS = (
    ("bold", "**bold**", "bold"),
    ("bold_", "__thick__", "thick"),
    ("italic", "*lean*", "lean"),
    ("italic_", "_slant_", "slant"),
    ("code", "`code`", "code"),
    ("strike", "~~gone~~", "gone"),
)


def _theme():
    from yvsai.ui import theme

    return theme.get(theme.DEFAULT)


def _style(kind: str) -> str:
    from yvsai.ui import render

    t = _theme()
    return {
        "bold": render.BOLD,
        "bold_": render.BOLD,
        "italic": render.ITAL,
        "italic_": render.ITAL,
        "code": render._ansi(t.accent),
        "strike": "\x1b[9m",
    }[kind]


def _visible(out: str) -> str:
    from yvsai.ui import render

    return render._ANSI.sub("", out)


class Holds:
    """What every case must be, whichever door drew it."""

    def assertDrawn(self, out: str, words: str, styled: dict[str, str]):
        from yvsai.ui import render

        stray = render._ANSI.sub("", out)
        self.assertNotIn("\x1b", stray, repr(out))
        self.assertEqual(" ".join(stray.split()), words, repr(out))
        for word, sgr in styled.items():
            self.assertIn(sgr + word, out, f"{word!r} not styled: {out!r}")


class InlineMd(Holds, unittest.TestCase):
    def md(self, text: str) -> str:
        from yvsai.ui import render

        return render.inline_md(text, _theme())

    def link_styles(self) -> dict[str, str]:
        from yvsai.ui import render

        return {"link": render._ansi(_theme().accent), URL: render.DIM}

    def test_a_span_before_a_link(self):
        for kind, src, word in SPANS:
            with self.subTest(kind):
                out = self.md(f"{src} and [link]({URL})")
                self.assertDrawn(
                    out,
                    f"{word} and link {URL}",
                    {word: _style(kind), **self.link_styles()},
                )

    def test_a_span_after_a_link(self):
        for kind, src, word in SPANS:
            with self.subTest(kind):
                out = self.md(f"[link]({URL}) then {src}")
                self.assertDrawn(
                    out,
                    f"link {URL} then {word}",
                    {word: _style(kind), **self.link_styles()},
                )

    def test_a_span_hard_against_a_link(self):
        for kind, src, word in SPANS:
            with self.subTest(kind):
                out = self.md(f"{src}[link]({URL})")
                self.assertDrawn(
                    out,
                    f"{word}link {URL}",
                    {word: _style(kind), **self.link_styles()},
                )

    def test_two_links_on_one_line_after_a_span(self):
        from yvsai.ui import render

        accent = render._ansi(_theme().accent)
        out = self.md(
            "see **this** and [one](https://a.example/x) or [two](u)"
        )
        self.assertDrawn(
            out,
            "see this and one https://a.example/x or two u",
            {
                "this": render.BOLD,
                "one": accent,
                "two": accent,
                "https://a.example/x": render.DIM,
            },
        )

    def test_a_link_inside_a_span(self):
        from yvsai.ui import render

        out = self.md(f"**[link]({URL})** done")
        self.assertDrawn(
            out, f"link {URL} done", {"link": render._ansi(_theme().accent)}
        )

    def test_emphasis_hard_against_a_span_is_still_emphasis(self):
        """An SGR ends in `m`, which the emphasis passes' lookarounds read as a
        word character: `b_i_` lost its italics."""
        from yvsai.ui import render

        for src, words, styled in (
            ("**b**_i_", "bi", {"b": render.BOLD, "i": render.ITAL}),
            ("__b__*i*", "bi", {"b": render.BOLD, "i": render.ITAL}),
            ("`c`_i_", "ci", {"i": render.ITAL}),
        ):
            with self.subTest(src):
                self.assertDrawn(self.md(src), words, styled)

    def test_a_held_mark_in_the_text_is_not_an_index(self):
        """The spans' escapes are held aside under two private-use marks while
        the passes run, as math always was."""
        for text in ("a 0 **b**", "99 *c*", "x"):
            with self.subTest(repr(text)):
                out = self.md(text)
                self.assertNotIn("", out)
                self.assertNotIn("", out)
                self.assertNotIn("\x1b", _visible(out))

    def test_math_still_converts_beside_a_link(self):
        out = self.md(f"area $x^2$ per [link]({URL})")
        self.assertEqual(
            " ".join(_visible(out).split()), f"area x² per link {URL}"
        )


def _stream(text: str, how: str, cols: int = 100) -> str:
    from yvsai.ui import render, theme

    buf = io.StringIO()
    render.set_sink(buf)
    render.set_width_hook(lambda: cols)
    try:
        sw = render.StreamWriter(theme.get(theme.DEFAULT))
        toks = list(text) if how == "char" else re.findall(r"\s*\S+|\s+", text)
        for tok in toks:
            sw.feed(tok)
        sw.finish()
    finally:
        render.set_width_hook(None)
        render.set_sink(io.StringIO())
    return buf.getvalue()


class ThroughTheStream(Holds, unittest.TestCase):
    def test_each_span_before_and_after_a_link(self):
        from yvsai.ui import render

        accent = render._ansi(_theme().accent)
        for kind, src, word in SPANS:
            for how in ("char", "word"):
                with self.subTest(kind=kind, how=how):
                    out = _stream(
                        f"Read {src} and [link]({URL}) then {src} again.\n",
                        how,
                    )
                    self.assertDrawn(
                        out,
                        f"Read {word} and link {URL} then {word} again.",
                        {word: _style(kind), "link": accent, URL: render.DIM},
                    )

    def test_two_links_on_one_line(self):
        from yvsai.ui import render

        accent = render._ansi(_theme().accent)
        for how in ("char", "word"):
            with self.subTest(how=how):
                out = _stream(
                    "Both `pip` and [one](https://a.example/x) or "
                    "[two](https://b.example/y) work.\n",
                    how,
                )
                self.assertDrawn(
                    out,
                    "Both pip and one https://a.example/x or two "
                    "https://b.example/y work.",
                    {"pip": accent, "one": accent, "two": accent},
                )


class ThroughThePanel(Holds, unittest.TestCase):
    def rows(self, text: str, width: int = 100) -> str:
        from yvsai.ui import render

        return "\n".join(render.markdown_rows(text, _theme(), width))

    def test_each_span_before_and_after_a_link(self):
        from yvsai.ui import render

        accent = render._ansi(_theme().accent)
        for kind, src, word in SPANS:
            with self.subTest(kind):
                out = self.rows(f"Read {src} and [link]({URL}) then {src}.")
                self.assertDrawn(
                    out,
                    f"Read {word} and link {URL} then {word}.",
                    {word: _style(kind), "link": accent, URL: render.DIM},
                )

    def test_a_bullet_with_two_links(self):
        from yvsai.ui import render

        accent = render._ansi(_theme().accent)
        out = self.rows("- **Sources:** [one](https://a.example/x), [two](u)")
        self.assertDrawn(
            out,
            "• Sources: one https://a.example/x, two u",
            {"Sources:": render.BOLD, "one": accent, "two": accent},
        )


if __name__ == "__main__":
    unittest.main()
