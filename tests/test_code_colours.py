"""Code is highlighted in the theme's own colours."""

from __future__ import annotations

import io
import unittest

from pygments.token import Comment, Keyword, Name, Number, String, Token
from rich.console import Console

from yvsai.ui import colourmath as cm
from yvsai.ui import render, theme


def bare(h: str) -> str:
    return h.lstrip("#").lower()


def rgb(h: str) -> str:
    h = bare(h)
    return f"38;2;{int(h[0:2], 16)};{int(h[2:4], 16)};{int(h[4:6], 16)}"


class TheMap(unittest.TestCase):
    def test_each_token_kind_takes_its_role(self):
        t = theme.get("moon", "dusk")
        st = render.syntax_theme(t)
        cases = {
            Keyword: t.syn_kw,
            String: t.syn_str,
            Name.Function: t.syn_fn,
            Number: t.syn_num,
            Name.Class: t.syn_type,
            Comment: t.syn_comment,
            # Pygments' root token is the empty tuple, which rich
            # never looks up, so plain text is mapped where it
            # lives
            Token.Text: t.text,
            Name: t.text,
            Name.Variable: t.text,
        }
        for token, colour in cases.items():
            with self.subTest(token=token):
                got = st.get_style_for_token(token).color
                self.assertEqual(got.triplet.hex, colour.lower())

    def test_no_token_falls_to_the_terminals_own_colour(self):
        from pygments.token import STANDARD_TYPES

        st = render.syntax_theme(theme.get("ledger", "day"))
        for token in STANDARD_TYPES:
            if token is Token:
                continue
            with self.subTest(token=token):
                self.assertIsNotNone(st.get_style_for_token(token).color)

    def test_the_roles_read_on_their_ground_at_every_time(self):
        for th in theme.all_themes():
            for role in ("syn_kw", "syn_str", "syn_fn", "syn_num", "syn_type"):
                with self.subTest(theme=f"{th.name} {th.light}", role=role):
                    self.assertGreaterEqual(
                        cm.contrast(getattr(th, role), th.ground), 4.5
                    )
            with self.subTest(theme=f"{th.name} {th.light}", role="comment"):
                self.assertGreaterEqual(
                    cm.contrast(th.syn_comment, th.ground), 4.0
                )


class TheBlock(unittest.TestCase):
    def setUp(self):
        prev = render._console
        self.addCleanup(setattr, render, "_console", prev)
        self.addCleanup(render.set_sink, None)

    def draw(self, t) -> str:
        # The body goes to the sink row by row (`render.w`), the frame
        # through the console: both are this buffer.
        buf = io.StringIO()
        render.set_sink(buf)
        render._console = Console(
            file=buf, width=80, force_terminal=True, color_system="truecolor"
        )
        render.code_block("def go():\n    return 'x'\n", "python", t)
        return buf.getvalue()

    def test_a_block_is_drawn_in_the_skins_colours(self):
        t = theme.get("ledger", "day")
        out = self.draw(t)
        self.assertIn(rgb(t.syn_kw), out)
        self.assertIn(rgb(t.syn_str), out)

    def test_two_skins_draw_one_block_differently(self):
        self.assertNotEqual(
            self.draw(theme.get("fool", "night")),
            self.draw(theme.get("verdigris", "day")),
        )


if __name__ == "__main__":
    unittest.main()
