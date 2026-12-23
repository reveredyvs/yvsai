"""The model's words reach the screen as text and never as a command."""

from __future__ import annotations

import unittest

from tests import SLACK
from tests.test_code_blocks import _Answer
from yvsai.ui import render


class TheStream(_Answer):
    def drawn(self) -> str:
        return "\n".join(self.tr.lines)

    def test_no_escape_or_control_reaches_the_transcript(self):
        self.say("hello \x01\x1b]0;pwned\x07\x02 world \x1b[2J and \x07bell\n")
        out = self.drawn()
        for bad in ("\x01", "\x02", "\x07", "\x1b]", "\x1b[2J"):
            self.assertNotIn(bad, out)
        self.assertIn("hello", out)
        self.assertIn("world", out)

    def test_a_sequence_split_across_chunks_still_cannot(self):
        sw = render.StreamWriter(self.t)
        for chunk in ("a \x1b", "]52;c;aGk=", "\x07 b\n"):
            sw.feed(chunk)
        sw.finish()
        self.assertNotIn("\x1b]", self.drawn())
        self.assertNotIn("\x07", self.drawn())

    def test_c1_controls_too(self):
        self.say("x \x9b2J \x9d0;t\x9c y\n")
        for bad in ("\x9b", "\x9d", "\x9c"):
            self.assertNotIn(bad, self.drawn())

    def test_one_stray_byte_takes_only_itself(self):
        r"""The OSC pattern ran from `\x9d` to the next terminator across
        newlines, and `”` mis-decoded as latin-1 is `â\x80\x9d`."""
        rq, lq = "”".encode().decode("latin-1"), "“".encode().decode("latin-1")
        self.say(
            f"He said {rq}hello, then {lq}a{rq} and {lq}b.\n\n"
            "Second paragraph.\n\n```text\nx = 1\n```\nlast words\n"
        )
        out = "\n".join(self.screen())
        for kept in ("hello, then", "and", "Second paragraph.", "x = 1"):
            self.assertIn(kept, out)
        self.assertIn("last words", out)

    def test_one_stray_byte_in_a_block_takes_only_itself(self):
        """A code block is cleaned whole, every line at once."""
        rq = "”".encode().decode("latin-1")
        self.say(f"```text\nx = '{rq}'\ny = 2\nz = 3\n```\n")
        out = "\n".join(self.screen())
        self.assertIn("y = 2", out)
        self.assertIn("z = 3", out)

    def test_a_rows_argument_keeps_what_follows_a_stray_byte(self):
        from yvsai.ui import fog

        self.assertEqual(fog._flat("a\x9d b\nc \x1b]0;d"), "a b c 0;d")

    def test_an_unclosed_escape_takes_only_its_introducer(self):
        self.say("a \x1b]0;never closed and the rest\nnext\x07 line\n")
        out = "\n".join(self.screen())
        self.assertIn("0;never closed and the rest", out)
        self.assertIn("next line", out)
        self.assertNotIn("\x1b", "\n".join(self.tr.lines).replace("\x1b[", ""))

    def test_a_closed_escape_still_goes_whole(self):
        """The control: a title or a clipboard write leaves nothing."""
        self.say("a \x1b]52;c;aGk=\x07b \x1b]0;t\x1b\\c\n")
        out = "\n".join(self.screen())
        self.assertIn("a b c", out)
        self.assertNotIn("52;c", out)

    def test_a_sequence_split_across_chunks_leaves_no_escape(self):
        """The stream arrives in chunks and a sequence may straddle two."""
        from yvsai.ui import render as R

        for cut in range(2, 14):
            text = "a \x1b]52;c;aGk=\x07 b \x1b[31mred\x1b[0m c\n"
            with self.subTest(cut=cut):
                self.tr.lines.clear()
                sw = R.StreamWriter(self.t)
                sw.feed(text[:cut])
                sw.feed(text[cut:])
                sw.finish()
                plain = R._ANSI.sub("", self.drawn())
                self.assertNotIn("\x1b", plain)
                self.assertNotIn("\x07", plain)
                self.assertIn("c", plain.split("red")[-1])

    def test_the_scrub_is_linear(self):
        import time

        for chunk in (
            "\x1b]" * 50_000,
            ("\x1b]" + "a" * 4000) * 25,
            "\x9d" * 100_000,
            "\x1b[" + "1;" * 50_000,
        ):
            t0 = time.thread_time()
            render._drawable(chunk)
            self.assertLess(time.thread_time() - t0, 0.2 * SLACK)

    def test_reasoning_too(self):
        sw = render.StreamWriter(self.t, markdown=False, at_line_start=True)
        sw.feed("think \x1b]8;;http://e\x1b\\x\x1b]8;;\x1b\\\n")
        sw.finish()
        self.assertNotIn("\x1b]", self.drawn())

    def test_a_tab_is_spaces(self):
        """Prose wraps on words, so the four collapse to the one gap."""
        self.say("a\tb\n")
        self.assertNotIn("\t", self.drawn())
        self.assertRegex(self.drawn(), r"a +b")

    def test_a_tab_in_a_fence_keeps_its_stops(self):
        self.say("```text\nab\tc\n```\n")
        self.assertIn("ab  c", self.drawn())

    def test_the_stored_answer_keeps_the_models_words(self):
        sw = render.StreamWriter(self.t)
        sw.feed("a\tb\n")
        sw.finish()
        self.assertEqual("".join(sw.buf), "a\tb\n")


if __name__ == "__main__":
    unittest.main()


class TheBandsText(_Answer):
    def setUp(self):
        super().setUp()
        render.end_batch()
        self.addCleanup(render.end_batch)

    HOSTILE = (
        "a \x1b]8;;https://e.com\x1b\\b\x1b]8;;\x1b\\ \x1b[2J\x07 \x01c\x02"
    )

    def test_a_body_and_an_argument_carry_none_of_it(self):
        render.tool_start("Bash", "echo " + self.HOSTILE, self.t)
        render.tool_block(
            "Bash",
            "echo " + self.HOSTILE,
            self.HOSTILE,
            self.t,
            ok=False,
            header_printed=True,
            view=None,
        )
        for blk in self.tr.blocks.values():
            self.tr.toggle(blk)
        drawn = "\n".join(self.tr.lines) + "\n".join(
            ln for b in self.tr.blocks.values() for ln in b.lines
        )
        drawn += "\n".join(b.summary for b in self.tr.blocks.values())
        for bad in ("\x1b]", "\x1b[2J", "\x07", "\x01", "\x02"):
            self.assertNotIn(bad, drawn)
