"""A code span is drawn as written."""

from __future__ import annotations

import io
import re
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

# Source, and what the span must draw.
LITERAL = (
    ("`__init__`", "__init__"),
    ("`__x__`", "__x__"),
    ("`*args`", "*args"),
    ("`**kwargs`", "**kwargs"),
    ("`*x*`", "*x*"),
    ("`a_b_c`", "a_b_c"),
    ("`_x_`", "_x_"),
    ("`~~x~~`", "~~x~~"),
    ("`$x$`", "$x$"),
    ("`$x^2$`", "$x^2$"),
    ("`\\(a_i\\)`", "\\(a_i\\)"),
    ("`[x](y)`", "[x](y)"),
    ("`\\`", "\\"),
    ("`C:\\path\\`", "C:\\path\\"),
    ("`` `x` ``", "`x`"),
    ("``a`b``", "a`b"),
    ("`` ` ``", "`"),
)


def _theme():
    from yvsai.ui import theme

    return theme.get(theme.DEFAULT)


def _code(content: str) -> str:
    from yvsai.ui import render

    return render._ansi(_theme().accent) + content + render.RESET


def _visible(out: str) -> str:
    from yvsai.ui import render

    return render._ANSI.sub("", out)


class Drawn:
    def assertLiteral(self, out: str, content: str):
        self.assertIn(_code(content), out, repr(out))
        self.assertNotIn("\x1b", _visible(out), repr(out))


class InlineMd(Drawn, unittest.TestCase):
    def md(self, text: str) -> str:
        from yvsai.ui import render

        return render.inline_md(text, _theme())

    def test_each_span_is_drawn_as_written(self):
        for src, content in LITERAL:
            with self.subTest(src):
                out = self.md(f"call {src} here")
                self.assertLiteral(out, content)
                self.assertEqual(_visible(out), f"call {content} here")

    def test_the_text_around_a_span_is_still_markdown(self):
        from yvsai.ui import render

        out = self.md("use `__init__` and **bold** with $x^2$ or *it*")
        self.assertLiteral(out, "__init__")
        self.assertIn(render.BOLD + "bold", out)
        self.assertIn(render.ITAL + "it", out)
        self.assertEqual(_visible(out), "use __init__ and bold with x² or it")

    def test_a_span_in_a_link_title_and_beside_one(self):
        from yvsai.ui import render

        out = self.md("see [`a]b`](https://ex.com/p) and `[x](y)`")
        self.assertLiteral(out, "a]b")
        self.assertLiteral(out, "[x](y)")
        self.assertIn(render.DIM + "https://ex.com/p", out)
        self.assertEqual(_visible(out), "see a]b https://ex.com/p and [x](y)")

    def test_emphasis_round_a_span(self):
        from yvsai.ui import render

        out = self.md("**the `**kwargs` part**")
        self.assertLiteral(out, "**kwargs")
        # Strong opens in the user's own colour, then bold.
        self.assertIn(render.BOLD + "the ", out)
        self.assertEqual(_visible(out), "the **kwargs part")

    def test_a_backtick_with_no_closer_is_a_backtick(self):
        from yvsai.ui import render

        out = self.md("a ` b **c** and `` d")
        self.assertIn(render.BOLD + "c", out)
        self.assertEqual(_visible(out), "a ` b c and `` d")

    def test_a_run_closes_only_on_a_run_of_its_own_length(self):
        out = self.md("``a ` b`` then `c`")
        self.assertLiteral(out, "a ` b")
        self.assertLiteral(out, "c")

    def test_a_span_of_spaces_keeps_them(self):
        self.assertLiteral(self.md("x `  ` y"), "  ")

    def test_many_backticks_cost_a_line(self):
        """No pattern scans to the end of the line for every opener."""
        import time

        text = " ".join("`" * (i % 7 + 1) + "x" for i in range(20000))
        t0 = time.perf_counter()
        self.md(text)
        self.assertLess(time.perf_counter() - t0, 1.0)


def _stream(text: str, how: str, cols: int = 120) -> str:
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
    return buf.getvalue()


class ThroughTheStream(Drawn, unittest.TestCase):
    def test_each_span_mid_line(self):
        for src, content in LITERAL:
            for how in ("char", "word"):
                with self.subTest(src=src, how=how):
                    out = _stream(f"Call {src} first, then go.\n", how)
                    self.assertLiteral(out, content)
                    self.assertEqual(
                        _visible(out).strip(),
                        f"Call {content} first, then go.",
                    )

    def test_a_line_that_opens_with_a_span(self):
        for src, content in LITERAL:
            for how in ("char", "word"):
                with self.subTest(src=src, how=how):
                    out = _stream(f"{src} is the name.\n", how)
                    self.assertLiteral(out, content)

    def test_a_bullet_of_python_names(self):
        for how in ("char", "word"):
            with self.subTest(how=how):
                out = _stream(
                    "- pass `*args` and `**kwargs` to `__init__` via "
                    "`a_b_c`\n",
                    how,
                )
                for content in ("*args", "**kwargs", "__init__", "a_b_c"):
                    self.assertLiteral(out, content)


class ThroughThePanel(Drawn, unittest.TestCase):
    def test_each_span(self):
        from yvsai.ui import render

        for src, content in LITERAL:
            with self.subTest(src):
                rows = render.markdown_rows(f"- see {src} now", _theme(), 80)
                self.assertLiteral("\n".join(rows), content)


if __name__ == "__main__":
    unittest.main()
