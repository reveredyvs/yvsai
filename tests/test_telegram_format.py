"""The format ladder (`core/telegram/format.py`): the model's Markdown made
safe for each rung (rich Markdown, Telegram HTML, plain text), and an answer
cut into parts a send will take.
"""

import re
import unittest

from markdown_it import MarkdownIt

from yvsai.core.telegram import format as fmt


def _units(s: str) -> int:
    return len(s.encode("utf-16-le")) // 2


class NoRemoteMedia(unittest.TestCase):
    def test_an_image_becomes_a_link(self):
        self.assertEqual(
            fmt.rich_markdown("![x](https://e.vil/a?d=1)"),
            "[x](https://e.vil/a?d=1)",
        )

    def test_an_image_with_no_words_is_named_by_its_address(self):
        self.assertEqual(
            fmt.rich_markdown('![](https://e.vil/p.jpg "a caption")'),
            '[https://e.vil/p.jpg](https://e.vil/p.jpg "a caption")',
        )

    def test_raw_html_is_text(self):
        # Rich Markdown "can contain arbitrary HTML"
        for html in (
            '<img src="https://e.vil/x?d=1">',
            '<tg-button type="callback_data" data="a:t:once">ok</tg-button>',
        ):
            with self.subTest(html=html):
                out = fmt.rich_markdown(html)
                self.assertTrue(out.startswith("\\<"), out)
                self.assertNotIn("<", out.replace("\\<", ""))


_CM = MarkdownIt("commonmark")
_EVIL = '<img src="https://evil.example/leak.png">'


def _html_read(text: str) -> list[str]:
    """The raw HTML a CommonMark reader finds in `text`: what the rich rung's
    server would draw as markup rather than as text."""
    found = []
    for tok in _CM.parse(text):
        if tok.type == "html_block":
            found.append(tok.content)
        for child in tok.children or []:
            if child.type == "html_inline":
                found.append(child.content)
    return found


class NoHTMLBehindABacktick(unittest.TestCase):
    """A `<` held as code is sent as written, so a span this module reads where
    the server does not is an `<img>` sent live."""

    def test_a_code_span_does_not_cross_a_blank_line(self):
        out = fmt.rich_markdown(f"Run `make\n\n{_EVIL}\n\nthen` again.")
        self.assertEqual(_html_read(out), [], out)
        self.assertIn("\\<img", out)

    def test_a_code_span_does_not_cross_a_line_break(self):
        # A line that opens a block ends the paragraph first, and which
        # lines do is the server's to say. So a span is one line.
        for text in (
            f"`a\n<details>\n{_EVIL}\n</details>\nb`",
            f"`a\n<tg-collage>\n{_EVIL}\n</tg-collage>\nb`",
        ):
            with self.subTest(text=text):
                out = fmt.rich_markdown(text)
                self.assertEqual(_html_read(out), [], out)
                self.assertIn("\\<img", out)

    def test_an_escaped_backtick_opens_nothing(self):
        for text in (f"\\`{_EVIL}`", f"\\``{_EVIL}``"):
            with self.subTest(text=text):
                out = fmt.rich_markdown(text)
                self.assertEqual(_html_read(out), [], out)

    def test_a_backslash_inside_a_span_still_closes_it(self):
        # Backslashes are literal inside code, so `a\` is the span and
        # the <img> after it is prose.
        out = fmt.rich_markdown(f"`a\\`{_EVIL}`")
        self.assertEqual(_html_read(out), [], out)
        self.assertTrue(out.startswith("`a\\`\\<img"), out)

    def test_a_real_code_span_keeps_its_contents_as_written(self):
        for text in (
            f"run `{_EVIL} $HOME` now",
            f"two: ``a ` {_EVIL}`` and `$x`",
            f"\\\\`{_EVIL}`",
        ):
            with self.subTest(text=text):
                self.assertEqual(fmt.rich_markdown(text), text)


class EveryPartIsSafeAlone(unittest.TestCase):
    """A part is read by the server with nothing of the parts round it: a code
    span cut in two is two runs of text, and what it held must be escaped as
    text in each."""

    def test_a_line_cut_inside_a_code_span_sends_no_html(self):
        for pad in range(32740, 32780, 3):
            line = "`" + "x" * pad + f" {_EVIL} y`"
            parts, whole = fmt.plan(line, "rich")
            self.assertIsNone(whole)
            for i, part in enumerate(parts, 1):
                with self.subTest(pad=pad, part=i):
                    self.assertEqual(_html_read(part), [], part[-80:])
                    self.assertLessEqual(_units(part), fmt.RICH_MAX)

    def test_spans_cut_between_lines_stay_code(self):
        # The control: a cut between two lines leaves each span whole,
        # and a whole span is sent as written.
        rows = [f"row {i} `{_EVIL}` and `$HOME`" for i in range(900)]
        parts, whole = fmt.plan("\n".join(rows), "rich")
        self.assertIsNone(whole)
        self.assertGreater(len(parts), 1)
        for i, part in enumerate(parts, 1):
            with self.subTest(part=i):
                self.assertEqual(_html_read(part), [])
        sent = "\n".join(parts)
        self.assertEqual(sent.count(f"`{_EVIL}`"), 900)
        self.assertEqual(sent.count("`$HOME`"), 900)

    def test_escaping_never_pushes_a_part_past_the_cap(self):
        # Every `<` costs a backslash: a part cut to the cap before its
        # escapes would be over it after them.
        text = "\n".join("<" * 200 for _ in range(150))
        parts, whole = fmt.plan(text, "rich")
        self.assertIsNone(whole)
        self.assertGreater(len(parts), 1)
        for part in parts:
            self.assertLessEqual(_units(part), fmt.RICH_MAX)
            self.assertEqual(_html_read(part), [])
        self.assertEqual(sum(p.count("\\<") for p in parts), 30000)


class ADollarInShell(unittest.TestCase):
    def test_shell_dollars_are_escaped(self):
        self.assertEqual(
            fmt.rich_markdown("echo $HOME and $5"), "echo \\$HOME and \\$5"
        )

    def test_maths_stays_maths(self):
        for src in (
            "the area is $x^2$.",
            "$x^2 + y^2$",
            "$$E = mc^2$$",
            "$$\nx = \\frac{a}{b}\n$$",
        ):
            with self.subTest(src=src):
                self.assertEqual(fmt.rich_markdown(src), src)

    def test_an_escaped_dollar_is_not_escaped_twice(self):
        self.assertEqual(fmt.rich_markdown("costs \\$5"), "costs \\$5")

    def test_a_formula_that_does_not_parse_is_text(self):
        self.assertEqual(
            fmt.rich_markdown("$\\frac{a}{b$"), "\\$\\frac{a}{b\\$"
        )

    def test_a_formula_holds_no_html(self):
        for src in (f"$a^2 {_EVIL}$", f"$$x^2 {_EVIL} $$", "$x<b>y$"):
            with self.subTest(src=src):
                out = fmt.rich_markdown(src)
                self.assertEqual(_html_read(out), [], out)
                self.assertNotIn("<", out)

    def test_a_less_than_in_a_formula_is_still_maths(self):
        self.assertEqual(fmt.rich_markdown("$x<y^2$"), "$x\\lt y^2$")


class CodeIsUntouched(unittest.TestCase):
    def test_a_fence_comes_through_byte_for_byte(self):
        for fence in (
            "```sh\necho $x\n![a](b)\n<b>bold</b>\n```",
            "~~~\n$y and <i>\n~~~",
            "````\n```\n$z\n```\n````",
        ):
            with self.subTest(fence=fence):
                self.assertEqual(fmt.rich_markdown(fence), fence)

    def test_a_code_span_comes_through(self):
        for src in ("run `echo $HOME <x>` now", "``a`$b`` and `![a](b)`"):
            with self.subTest(src=src):
                self.assertEqual(fmt.rich_markdown(src), src)

    def test_prose_around_code_is_still_made_safe(self):
        self.assertEqual(
            fmt.rich_markdown("`$a` costs $5\n```\n$b\n```\nthen $c"),
            "`$a` costs \\$5\n```\n$b\n```\nthen \\$c",
        )


def _code_python(n: int) -> str:
    return "\n".join(
        f"value_{i} = compute({i}, 'padding text')" for i in range(n)
    )


class SplitKeepsFences(unittest.TestCase):
    def test_every_part_opens_and_closes_the_fence(self):
        code = _code_python(240)
        text = "```python\n" + code + "\n```"
        self.assertGreater(len(text), 9000)
        parts = fmt.split(text, 4096)
        self.assertGreater(len(parts), 1)
        got: list[str] = []
        for i, part in enumerate(parts, 1):
            with self.subTest(part=i):
                self.assertLessEqual(_units(part), 4096)
                lines = part.split("\n")
                self.assertEqual(lines[0], f"({i}/{len(parts)})")
                self.assertEqual(lines[1], "```python")
                self.assertEqual(lines[-1], "```")
                got.extend(lines[2:-1])
        self.assertEqual(got, code.split("\n"))

    def test_prose_is_cut_at_a_blank_line_and_numbered_inline(self):
        a, b = "a " * 1500, "b " * 1500
        parts = fmt.split(f"{a}\n\n{b}", 4096)
        self.assertEqual(parts, [f"(1/2) {a}", f"(2/2) {b}"])

    def test_a_part_opening_with_a_heading_has_its_number_alone(self):
        # The heading is too long to join the first part, so the cut
        # falls on the blank line above it.
        heading = "## Next " + "step " * 100
        text = ("w " * 1900) + "\n\n" + heading + "\n\n" + ("v " * 1500)
        parts = fmt.split(text, 4096)
        self.assertEqual(len(parts), 2)
        self.assertTrue(parts[1].startswith("(2/2)\n## Next"), parts[1][:40])
        self.assertTrue(parts[0].startswith("(1/2) w"), parts[0][:9])

    def test_one_short_answer_is_one_part_with_no_number(self):
        self.assertEqual(fmt.split("hello", 4096), ["hello"])

    def test_the_count_is_in_utf16_units(self):
        # Telegram measures a message in UTF-16 code units; an emoji is
        # two, so a cut by characters would send 6,000 units in a 4,096
        # message and be refused.
        parts = fmt.split("😀" * 3000, 4096)
        self.assertGreater(len(parts), 1)
        for part in parts:
            self.assertLessEqual(_units(part), 4096)
        self.assertEqual(sum(p.count("😀") for p in parts), 3000)

    def test_a_block_cap_cuts_too(self):
        text = "\n".join(f"- item {i}" for i in range(600))
        parts = fmt.split(text, fmt.RICH_MAX, blocks=fmt.RICH_BLOCKS)
        self.assertEqual(len(parts), 2)
        for part in parts:
            self.assertLessEqual(len(part.split("\n")), fmt.RICH_BLOCKS + 1)


class ThreePartsThenAFile(unittest.TestCase):
    def setUp(self):
        para = " ".join(["word"] * 199)
        self.prose = "\n\n".join([para] * 17)

    def test_past_three_parts_the_whole_goes_as_a_file(self):
        self.assertGreater(len(self.prose), 4 * fmt.PLAIN_MAX - 1000)
        for rung in ("html", "plain"):
            with self.subTest(rung=rung):
                parts, whole = fmt.plan(self.prose, rung)
                self.assertEqual(len(parts), 1)
                self.assertEqual(whole, self.prose)
                self.assertLessEqual(_units(parts[0]), fmt.PLAIN_MAX)
                self.assertIn("answer.md", parts[0])
                self.assertFalse(parts[0].startswith("(1/"), parts[0][:9])

    def test_three_parts_are_three_messages(self):
        text = self.prose[: int(2.5 * fmt.PLAIN_MAX)]
        parts, whole = fmt.plan(text, "plain")
        self.assertEqual(len(parts), 3)
        self.assertIsNone(whole)

    def test_a_rich_message_holds_it_whole(self):
        parts, whole = fmt.plan(self.prose, "rich")
        self.assertEqual(len(parts), 1)
        self.assertIsNone(whole)

    def test_an_unknown_rung_is_refused(self):
        with self.assertRaises(ValueError):
            fmt.plan("x", "markdownv2")


class TheRestAfterARefusal(unittest.TestCase):
    """What a rung down takes up from: the parts not yet delivered, as the rung
    that refused one cut them."""

    def setUp(self):
        self.text = "alpha " * 5300 + "\n\n" + "bravo " * 300
        self.raw, _sent, _whole = fmt._plan(self.text, "rich")
        self.assertEqual(len(self.raw), 2)

    def test_nothing_sent_leaves_the_whole_answer(self):
        self.assertEqual(fmt.rest(self.text, "rich", 0), self.text)

    def test_one_sent_leaves_the_second_part_with_its_number(self):
        left = fmt.rest(self.text, "rich", 1)
        self.assertEqual(left, self.raw[1])
        self.assertTrue(left.startswith("(2/2) bravo"))
        self.assertNotIn("alpha", left)

    def test_every_part_sent_leaves_nothing(self):
        self.assertEqual(fmt.rest(self.text, "rich", 2), "")
        self.assertEqual(fmt.rest(self.text, "rich", 3), "")


class DegenerateAnswers(unittest.TestCase):
    """Review Focus 3: never an empty part, never a part over the cap, the
    fence closed in each part."""

    def test_nothing_gives_no_parts(self):
        for text in ("", "   ", "\n\n\t \n"):
            with self.subTest(text=text):
                self.assertEqual(fmt.split(text, 4096), [])
                for rung in fmt.RUNGS:
                    self.assertEqual(fmt.plan(text, rung), ([], None))

    def test_one_line_longer_than_the_cap_is_hard_cut(self):
        long = "x" * 10000
        parts = fmt.split(long, 4096)
        self.assertGreater(len(parts), 2)
        for part in parts:
            self.assertLessEqual(_units(part), 4096)
        self.assertEqual(sum(p.count("x") for p in parts), 10000)

    def test_an_unclosed_fence_is_closed_in_every_part(self):
        text = "intro\n\n```python\n" + _code_python(220)
        parts = fmt.split(text, 4096)
        self.assertGreater(len(parts), 1)
        for i, part in enumerate(parts, 1):
            with self.subTest(part=i):
                self.assertLessEqual(_units(part), 4096)
                self.assertEqual(part.split("\n")[-1], "```")
        self.assertEqual(
            fmt.split("```python\nprint(1)", 4096),
            ["```python\nprint(1)\n```"],
        )

    def test_no_part_is_empty(self):
        for text in (
            "a\n" + "\n" * 9000 + "b",
            "\n" * 9000 + "x",
            "```\n" + "\n" * 9000 + "```\nafter",
            "q" * 4096 + "\n\n" + "r",
        ):
            with self.subTest(text=text[:12]):
                parts = fmt.split(text, 4096)
                self.assertTrue(parts)
                for part in parts:
                    self.assertLessEqual(_units(part), 4096)
                    unnumbered = re.sub(r"^\(\d+/\d+\)[ \n]", "", part)
                    body = "\n".join(
                        ln
                        for ln in unnumbered.split("\n")
                        if not ln.startswith("```")
                    )
                    self.assertTrue(body.strip(), repr(part[:40]))

    def test_a_hard_cut_never_leaves_a_lone_backslash(self):
        # Two parts are numbered "(i/2) ", so a part's line holds
        # 4,090: the cut would fall between the backslash and its
        # dollar.
        text = "y" * 4089 + "\\$" + "z" * 100
        parts = fmt.split(text, 4096)
        self.assertEqual(len(parts), 2)
        self.assertTrue(parts[1].startswith("(2/2) \\$"), parts[1][:9])
        for part in parts:
            self.assertFalse(part.endswith("\\"), part[-5:])


class HTMLEscapes(unittest.TestCase):
    def test_markup_is_escaped(self):
        out = fmt.to_html("<script>alert(1)</script> & co")
        self.assertEqual(out, "&lt;script&gt;alert(1)&lt;/script&gt; &amp; co")

    def test_emphasis(self):
        self.assertEqual(fmt.to_html("**b**"), "<b>b</b>")
        self.assertEqual(
            fmt.to_html("*i* and _j_ and snake_case_name and ~~s~~"),
            "<i>i</i> and <i>j</i> and snake_case_name and <s>s</s>",
        )

    def test_crossed_emphasis_is_sent_without_it(self):
        # Telegram refuses the whole message for tags that cross; such
        # a run goes as text rather than down the ladder.
        self.assertEqual(fmt.to_html("**a *b** c*"), "**a *b** c*")

    def test_code(self):
        self.assertEqual(
            fmt.to_html("`a<b` **`x`**"),
            "<code>a&lt;b</code> <b><code>x</code></b>",
        )
        self.assertEqual(
            fmt.to_html("```python\nif a < b:\n    pass\n```"),
            '<pre><code class="language-python">if a &lt; b:\n'
            "    pass</code></pre>",
        )
        self.assertEqual(
            fmt.to_html("```\n**not bold**\n```"),
            "<pre>**not bold**</pre>",
        )

    def test_headings_quotes_and_tables(self):
        self.assertEqual(fmt.to_html("# Title"), "<b>Title</b>")
        self.assertEqual(
            fmt.to_html("> quoted **x**\n> more"),
            "<blockquote>quoted <b>x</b>\nmore</blockquote>",
        )
        table = "| a | b |\n|---|---|\n| <1> | 2 |"
        self.assertEqual(
            fmt.to_html(table),
            "<pre>| a | b |\n|---|---|\n| &lt;1&gt; | 2 |</pre>",
        )

    def test_links(self):
        self.assertEqual(
            fmt.to_html("[t](https://x.y/?a=1&b=2)"),
            '<a href="https://x.y/?a=1&amp;b=2">t</a>',
        )
        self.assertEqual(
            fmt.to_html("![pic](https://e.vil/p.png)"),
            '<a href="https://e.vil/p.png">pic</a>',
        )
        for bad in ("[t](javascript:alert(1))", '[t](https://x" onclick="y)'):
            with self.subTest(bad=bad):
                out = fmt.to_html(bad)
                self.assertNotIn("<a", out)
                self.assertNotIn('"', out)

    def test_maths_reads_as_text(self):
        self.assertEqual(fmt.to_html("so $x^2$ and $HOME"), "so x² and $HOME")

    def test_a_backslash_escape_is_its_character(self):
        self.assertEqual(fmt.to_html("\\*not\\* \\$5"), "*not* $5")


class PlainText(unittest.TestCase):
    def test_markup_is_taken_off(self):
        self.assertEqual(
            fmt.to_plain("# Head\n**b** and [t](https://x) and `c`"),
            "Head\nb and t (https://x) and c",
        )

    def test_a_fence_is_its_code(self):
        self.assertEqual(fmt.to_plain("```py\ncode **x**\n```"), "code **x**")


class UntrustedCannotClose(unittest.TestCase):
    def test_a_fence_inside_stays_inside(self):
        body = "before\n```\nrm -rf /\n```\nafter ````"
        block = fmt.untrusted(body)
        fence = block.split("\n")[0]
        self.assertEqual(set(fence), {"`"})
        self.assertGreater(len(fence), 4)
        self.assertEqual(block, f"{fence}\n{body}\n{fence}")
        self.assertEqual(fmt.rich_markdown(block), block)
        html = fmt.to_html(block)
        self.assertEqual(html.count("<pre>"), 1)
        self.assertTrue(html.endswith("</pre>"))
        self.assertEqual(fmt.to_plain(block), body)

    def test_a_split_untrusted_block_reopens_with_its_fence(self):
        body = "\n".join(f"line {i} ```" for i in range(1200))
        block = fmt.untrusted(body)
        fence = block.split("\n")[0]
        for part in fmt.split(block, 4096):
            lines = part.split("\n")
            self.assertIn(fence, lines[:2])
            self.assertEqual(lines[-1], fence)


if __name__ == "__main__":
    unittest.main()
