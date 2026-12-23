"""The half of the screen you read."""

from __future__ import annotations

import re
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

_ANSI = re.compile(r"\x1b\[[0-9;]*m")


def bare(s: str) -> str:
    return _ANSI.sub("", s)


class OneWordOneMeaning(unittest.TestCase):
    """`fog` named two things in one module."""

    def test_the_compaction_rule_is_the_veil(self):
        from yvsai.ui import render

        self.assertTrue(hasattr(render, "veil"))

    def test_fog_names_only_the_band(self):
        from yvsai.ui import render

        self.assertFalse(
            callable(getattr(render, "fog", None)),
            "render.fog() is back and now means two things",
        )

    def test_the_band_helpers_are_untouched(self):
        # The control. Renaming the wrong one would pass the test
        # above.
        from yvsai.ui import render

        for name in ("fog_open", "fog_line", "end_batch"):
            self.assertTrue(hasattr(render, name), name)


if __name__ == "__main__":
    unittest.main()


class TheQuestionIsACard(unittest.TestCase):
    """You have to be able to find where you spoke."""

    def draw(self, text: str, cols: int = 84) -> list[str]:
        from yvsai.ui import render, theme

        import io as _io

        buf = _io.StringIO()
        self.addCleanup(render.set_sink, render._sink)
        self.addCleanup(render.set_width_hook, render._width_hook)
        render.set_sink(buf)
        render.set_width_hook(lambda: cols + 2)
        render.user_line(text, theme.get(theme.DEFAULT), timestamp=True)
        return [bare(x) for x in buf.getvalue().splitlines() if x.strip()]

    def test_it_opens_with_a_full_width_rule(self):
        from yvsai.ui.render import visible_len

        rows = self.draw("what is the glob path bug?")
        self.assertEqual(visible_len(rows[0]), 84, repr(rows[0]))

    def test_the_rule_carries_the_time(self):
        rows = self.draw("what is the glob path bug?")
        self.assertRegex(rows[0], r"\d\d:\d\d")

    def test_what_you_typed_is_below_it(self):
        rows = self.draw("what is the glob path bug?")
        self.assertIn("what is the glob path bug?", "\n".join(rows[1:]))

    def test_a_long_message_hangs_under_itself(self):
        # The reason hang() exists: the second line of anything longer
        # than the terminal started at column zero, unaligned.
        rows = self.draw("word " * 60)
        indents = {len(r) - len(r.lstrip()) for r in rows[1:]}
        self.assertEqual(len(indents), 1, f"ragged: {indents}")


class TheAnswerCarriesABar(unittest.TestCase):
    def draw(self, cols: int = 84) -> str:
        import io as _io

        from yvsai.ui import render, theme

        buf = _io.StringIO()
        self.addCleanup(render.set_sink, render._sink)
        self.addCleanup(render.set_width_hook, render._width_hook)
        render.set_sink(buf)
        render.set_width_hook(lambda: cols + 2)
        render.assistant_open(theme.get(theme.DEFAULT))
        render.w("the answer\n")
        return bare(buf.getvalue())

    def test_the_answer_opens_with_the_bar(self):
        self.assertIn("▎", self.draw())

    def test_the_bar_is_not_the_fog_gutter(self):
        # The control. One vocabulary means distinct weights, not one
        # glyph doing two jobs.
        self.assertNotIn("┆", self.draw())


class CodeHasHardEdges(unittest.TestCase):
    """A block frequently contains its own box-drawing."""

    def draw(self, md: str, cols: int = 84) -> list[str]:
        import io as _io

        from yvsai.ui import render, theme

        buf = _io.StringIO()
        self.addCleanup(render.set_sink, render._sink)
        self.addCleanup(render.set_width_hook, render._width_hook)
        render.set_sink(buf)
        render.set_width_hook(lambda: cols + 2)
        sw = render.StreamWriter(theme.get(theme.DEFAULT))
        for ch in md:
            sw.feed(ch)
        sw.finish()
        return [bare(x) for x in buf.getvalue().splitlines()]

    def test_a_fence_names_its_language(self):
        rows = self.draw("here:\n\n```python\nx = 1\n```\n")
        self.assertIn("python", "\n".join(rows))

    def test_the_block_is_closed_at_both_ends(self):
        rows = self.draw("here:\n\n```python\nx = 1\n```\n")
        ruled = [r for r in rows if "━" in r]
        self.assertGreaterEqual(len(ruled), 2, f"unfenced: {rows}")

    def test_no_row_is_padded_to_the_full_width(self):
        rows = self.draw("here:\n\n```python\nx = 1\n```\n")
        body = [r for r in rows if "x = 1" in r]
        self.assertTrue(body)
        self.assertEqual(body[0], body[0].rstrip(), repr(body[0]))

    def test_a_heading_gets_a_rule_not_a_colour(self):
        rows = self.draw("## The two paths\n\nprose\n")
        i = next(i for i, r in enumerate(rows) if "The two paths" in r)
        self.assertTrue(
            any("─" in r or "━" in r for r in rows[i : i + 2]),
            f"a heading marked by colour alone: {rows[i : i + 2]}",
        )

    def test_prose_is_not_ruled(self):
        # The control. Ruling everything would satisfy the test above
        # and turn the answer into a grid.
        rows = self.draw("just a sentence, nothing structural.\n")
        self.assertFalse([r for r in rows if "━" in r or "─" in r], rows)
