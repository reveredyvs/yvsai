"""Math in an answer is drawn as text."""

from __future__ import annotations

import io
import re
import unittest

from tests import SLACK
from yvsai.ui import mathtext, render, theme

_ANSI = re.compile(r"\x1b\[[0-9;]*m")
T = theme.get(theme.DEFAULT)


def md(text: str) -> str:
    return _ANSI.sub("", render.inline_md(text, T))


class DollarsThatAreNotMath(unittest.TestCase):
    def test_shell_and_money_come_through_unchanged(self):
        for text in (
            "set $HOME first",
            "export PATH=$PATH:$HOME/bin",
            "it costs $5 and $10",
            "run $(date) now",
            "copy ${A}/${B} there",
            "cd $HOME/$USER",
            "echo $HOME_DIR/$X",
            "the pid is $$ here",
            "a lone $ sign",
            "price US$ 5 or $ 6",
            "it is $1, $2 and $3",
            "echo $a+$b",
            "test $x=$y",
            "cp $dir_a/$f",
            "while $i<$n",
            "so $n$th",
        ):
            with self.subTest(text=text):
                self.assertEqual(md(text), text)

    def test_the_hold_marks_in_the_text_itself_are_harmless(self):
        out = md("odd \ue000 7 \ue001 then $\\alpha$")
        self.assertIn("α", out)
        self.assertNotIn("\ue000", out)

    def test_a_regex_group_is_not_math(self):
        for text in (
            "sed 's/\\(a\\)\\(b\\)/\\2\\1/'",
            "grep '\\([0-9]*\\)' f",
            "escape \\( and \\) in BRE",
            "match \\(foo\\)bar",
            "a group \\(a\\) here",
        ):
            with self.subTest(text=text):
                self.assertEqual(md(text), text)

    def test_hostile_text_ends_quickly(self):
        import time

        for text in (
            "\\(" * 10000,
            "\\( x" + " " * 20000,
            "$x" + " y" * 10000,
            "$$" + "x" * 20000,
        ):
            with self.subTest(n=len(text)):
                t0 = time.perf_counter()
                md(text)
                self.assertLess(time.perf_counter() - t0, 0.2 * SLACK)

    def test_not_inside_a_code_span(self):
        self.assertEqual(md("try `$\\alpha$` here"), "try $\\alpha$ here")

    def test_an_escaped_dollar_is_a_dollar(self):
        self.assertEqual(
            md("pay \\$5 or \\$\\alpha"), "pay \\$5 or \\$\\alpha"
        )


class InlineMath(unittest.TestCase):
    def test_greek(self):
        self.assertEqual(md("angle $\\alpha + \\beta$ ok"), "angle α + β ok")
        self.assertEqual(mathtext.inline("\\Omega\\pi"), "Ωπ")

    def test_scripts(self):
        self.assertEqual(mathtext.inline("x^2"), "x²")
        self.assertEqual(mathtext.inline("x_i"), "xᵢ")
        self.assertEqual(mathtext.inline("x^{n+1}"), "xⁿ⁺¹")
        self.assertEqual(mathtext.inline("a_{ij}^2"), "aᵢⱼ²")

    def test_a_script_unicode_cannot_spell_is_flat(self):
        # No superscript q exists; the group is spelled out whole
        # rather than half converted.
        self.assertEqual(mathtext.inline("x^{q+1}"), "x^(q+1)")
        self.assertEqual(mathtext.inline("x^q"), "x^q")

    def test_fractions(self):
        self.assertEqual(mathtext.inline("\\frac{a}{b}"), "a/b")
        self.assertEqual(mathtext.inline("\\frac{n(n+1)}{2}"), "n(n+1)/2")
        self.assertEqual(mathtext.inline("\\frac{a+b}{c}"), "(a + b)/c")

    def test_roots(self):
        self.assertEqual(mathtext.inline("\\sqrt{x}"), "√x")
        self.assertEqual(mathtext.inline("\\sqrt{x+1}"), "√(x + 1)")
        self.assertEqual(mathtext.inline("\\sqrt[3]{x}"), "³√x")

    def test_operators_and_relations(self):
        self.assertEqual(
            mathtext.inline("a \\le b \\ne c \\approx d"), "a ≤ b ≠ c ≈ d"
        )
        self.assertEqual(mathtext.inline("x \\in A \\cup B"), "x ∈ A ∪ B")
        self.assertEqual(mathtext.inline("2\\cdot 3 \\times 4"), "2·3 × 4")
        self.assertEqual(
            mathtext.inline("f \\to g \\Rightarrow h"), "f → g ⇒ h"
        )
        self.assertEqual(mathtext.inline("-x"), "−x")

    def test_function_names(self):
        self.assertEqual(
            mathtext.inline("T(n) = O(n \\log n)"), "T(n) = O(n log n)"
        )

    def test_an_unknown_command_is_left_as_written(self):
        self.assertEqual(mathtext.inline("\\foo{x} + 1"), "\\foo{x} + 1")
        self.assertEqual(md("see $\\zeta + \\qux$"), "see ζ + \\qux")

    def test_text_keeps_its_spaces(self):
        self.assertEqual(
            mathtext.inline("x \\text{ if } y"), "x  if  y".replace("  ", " ")
        )

    def test_blackboard(self):
        self.assertEqual(mathtext.inline("x \\in \\mathbb{R}"), "x ∈ ℝ")

    def test_the_other_delimiters(self):
        self.assertEqual(md("so \\(x^2\\) holds"), "so x² holds")
        self.assertEqual(md("so $$x^2$$ holds"), "so x² holds")

    def test_math_beside_emphasis(self):
        self.assertEqual(md("**bold** and $a_i + b_j$"), "bold and aᵢ + bⱼ")

    def test_broken_math_is_left_as_written(self):
        self.assertEqual(md("odd $\\frac{a}{$ here"), "odd $\\frac{a}{$ here")

    def test_every_glyph_is_one_cell(self):
        src = (
            "\\alpha\\beta\\gamma\\delta\\Sigma\\Omega x^2 x_i \\le \\ge "
            "\\ne \\infty \\sum \\int \\partial \\nabla \\forall \\exists"
        )
        out = mathtext.inline(src)
        for ch in out:
            self.assertLessEqual(render.visible_len(ch), 1, repr(ch))


class DisplayMath(unittest.TestCase):
    def test_a_fraction_is_stacked(self):
        rows = mathtext.display("\\frac{n(n+1)}{2}")
        self.assertEqual(
            [r.rstrip() for r in rows], ["n(n+1)", "──────", "  2"]
        )

    def test_the_relation_sits_on_the_rule(self):
        rows = mathtext.display("x = \\frac{a}{b}")
        self.assertEqual(
            [r.rstrip() for r in rows], ["    a", "x = ─", "    b"]
        )

    def test_a_sum_takes_its_limits_above_and_below(self):
        rows = mathtext.display("\\sum_{i=1}^{n} i = \\frac{n(n+1)}{2}")
        plain = [r.rstrip() for r in rows]
        self.assertEqual(len(plain), 3)
        self.assertIn("n", plain[0])
        self.assertIn("Σ", plain[1])
        self.assertIn("──────", plain[1])
        self.assertTrue(plain[2].startswith("i=1"))

    def test_every_row_is_one_width(self):
        for src in (
            "\\frac{1}{1+\\frac{1}{x}}",
            "\\sqrt{\\frac{a}{b}} + \\sum_{k=0}^{\\infty} x^k",
            "e^{i\\pi} + 1 = 0",
        ):
            with self.subTest(src=src):
                rows = mathtext.display(src)
                self.assertEqual(
                    len({render.visible_len(r) for r in rows}), 1, rows
                )

    def test_unparseable_display_is_none(self):
        self.assertIsNone(mathtext.display("\\frac{a}{"))


class InTheStream(unittest.TestCase):
    """Driven a character at a time, as the model's text arrives."""

    def render(self, text: str, cols: int = 80) -> list[str]:
        buf = io.StringIO()
        render.set_sink(buf)
        render.set_width_hook(lambda: cols + 2)
        self.addCleanup(render.set_width_hook, None)
        self.addCleanup(render.set_sink, io.StringIO())
        sw = render.StreamWriter(T, at_line_start=True)
        for ch in text:
            sw.feed(ch)
        sw.finish()
        return [_ANSI.sub("", ln) for ln in buf.getvalue().splitlines()]

    def test_inline_math_in_prose(self):
        out = self.render("the angle $\\theta^2$ is small\n")
        self.assertIn("the angle θ² is small", "\n".join(out))

    def test_a_formula_with_spaces_arrives_whole(self):
        # Streamed word by word, `$\\alpha` and `+` and `\\beta$` are
        # three emits and none of them is a span.
        out = self.render("so $\\alpha + \\beta = \\gamma$ holds\n")
        self.assertIn("so α + β = γ holds", "\n".join(out))

    def test_a_display_block_is_stacked_inside_its_cap(self):
        out = self.render("so:\n\n$$\n\\frac{a+b}{2}\n$$\n\ndone\n")
        joined = "\n".join(out)
        self.assertIn("math", joined)
        self.assertIn("a + b", joined)
        self.assertIn("─────", joined)
        self.assertNotIn("$$", joined)
        self.assertIn("done", joined)

    def test_a_one_line_display(self):
        out = self.render("$$x^2 + y^2 = r^2$$\n")
        self.assertIn("x² + y² = r²", "\n".join(out))
        self.assertNotIn("$$", "\n".join(out))

    def test_nothing_inside_a_fence_is_touched(self):
        out = self.render("```sh\necho $HOME $x^2$\n```\n")
        self.assertIn("echo $HOME $x^2$", "\n".join(out))

    def test_an_unclosed_display_block_is_printed_as_written(self):
        out = self.render("$$\n\\frac{a}{b}\n")
        joined = "\n".join(out)
        self.assertIn("\\frac{a}{b}", joined)

    def test_an_unclosed_block_does_not_hold_the_rest_of_the_answer(self):
        out = self.render(
            "$$\nprose here\n\n```py\nx = 1\n```\nmore **bold**\n"
        )
        joined = "\n".join(out)
        self.assertIn("$$", joined)
        self.assertIn("prose here", joined)
        self.assertIn("py", joined)
        self.assertNotIn("```", joined)
        self.assertIn("more bold", joined)

    def test_a_line_that_is_a_regex_class_is_not_display_math(self):
        out = self.render("\\[0-9\\]\n")
        joined = "\n".join(out)
        self.assertIn("0-9", joined)
        self.assertNotIn("math", joined)

    def test_a_block_too_long_to_be_math_is_let_go(self):
        lines = "".join(f"line {i}\n" for i in range(30))
        out = self.render("$$\n" + lines + "end\n")
        self.assertIn("line 29", "\n".join(out))

    def test_every_display_row_measures_its_width(self):
        buf = io.StringIO()
        render.set_sink(buf)
        render.set_width_hook(lambda: 82)
        self.addCleanup(render.set_width_hook, None)
        self.addCleanup(render.set_sink, io.StringIO())
        sw = render.StreamWriter(T, at_line_start=True)
        sw.feed("$$\n\\sum_{i=1}^{n} i = \\frac{n(n+1)}{2}\n$$\n")
        sw.finish()
        rows = [r for r in buf.getvalue().splitlines() if r.strip()]
        for r in rows:
            self.assertEqual(render.visible_len(r), len(_ANSI.sub("", r)))
            self.assertLessEqual(render.visible_len(r), 80)


if __name__ == "__main__":
    unittest.main()
