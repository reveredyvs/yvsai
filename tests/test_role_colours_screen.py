"""A theme switch reaches every line already on the screen."""

from __future__ import annotations

import asyncio
import io
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from prompt_toolkit.application.current import create_app_session
from prompt_toolkit.data_structures import Size
from prompt_toolkit.output.vt100 import Vt100_Output
from prompt_toolkit.renderer import _StyleStringToAttrsCache
from prompt_toolkit.styles import Style

from yvsai.core import session as session_mod
from yvsai.ui import render, roles, theme
from yvsai.ui.screen import Screen, Transcript


def bare(h: str) -> str:
    return h.lstrip("#").lower()


def rgb(h: str) -> str:
    h = bare(h)
    return f"38;2;{int(h[0:2], 16)};{int(h[2:4], 16)};{int(h[4:6], 16)}"


class _Out(io.StringIO):
    encoding = "utf-8"

    def isatty(self) -> bool:
        return True


def screen(real, **kw):
    out = _Out()
    vt = Vt100_Output(out, lambda: Size(rows=24, columns=80), term="xterm")
    ctx = create_app_session(output=vt)
    ctx.__enter__()
    tr = Transcript()
    sc = Screen(real, str(Path(tempfile.mkdtemp()) / "h"), tr, **kw)
    return sc, tr, out, ctx


class _OnScreen(unittest.TestCase):
    def setUp(self):
        self.real = theme.get("fool", "night")
        self.sc, self.tr, self.out, self.ctx = screen(self.real)
        render.set_sink(self.tr)
        render.set_transcript(self.tr)
        self.addCleanup(render.set_sink, None)
        self.addCleanup(render.set_transcript, None)
        self.addCleanup(self.ctx.__exit__, None, None, None)

    def resolve(self, style_str: str):
        """What the renderer will draw for `style_str`, through the cache the
        renderer itself builds from the application."""
        cache = _StyleStringToAttrsCache(
            Style.from_dict(self.sc._styles()).get_attrs_for_style_str,
            self.sc.app.style_transformation,
        )
        return cache[style_str]

    def style_of(self, needle: str) -> str:
        for style, text in self.tr.formatted():
            if needle in text:
                return style
        self.fail(f"{needle!r} is not on screen")


class TheSwitchReachesOldLines(_OnScreen):
    def test_a_line_written_before_a_switch_takes_the_new_colours(self):
        t = roles.sentinel_theme(self.real)  # what Session.t hands out
        render.console().print(f"[{t.accent}]hello[/]")
        style = self.style_of("hello")
        self.assertEqual(self.resolve(style).color, bare(self.real.accent))

        day = theme.get("ledger", "day")
        self.sc.restyle(day)
        self.assertEqual(self.resolve(style).color, bare(day.accent))

    def test_a_code_block_written_before_a_switch_takes_the_new_colours(self):
        # A block's rows are captured from rich and written to the sink
        # as ANSI, the one path that is not a markup string
        t = roles.sentinel_theme(self.real)
        render.code_block("def go():\n    pass\n", "python", t)
        style = self.style_of("def")
        self.assertEqual(self.resolve(style).color, bare(self.real.syn_kw))
        day = theme.get("ledger", "day")
        self.sc.restyle(day)
        self.assertEqual(self.resolve(style).color, bare(day.syn_kw))

    def test_without_the_transformation_the_line_keeps_its_sentinel(self):
        # The control: it is the transformation that recolours, not the
        # line being written in the live colour.
        t = roles.sentinel_theme(self.real)
        render.console().print(f"[{t.accent}]hello[/]")
        attrs = Style.from_dict(self.sc._styles()).get_attrs_for_style_str(
            self.style_of("hello")
        )
        self.assertTrue(roles.is_sentinel(attrs.color))

    def test_a_composed_fragment_resolves_too(self):
        # The status line and the rules are fragments built from the
        # screen's own theme, not parsed ANSI.
        self.assertTrue(roles.is_sentinel(self.sc.theme.muted))
        out = self.resolve(self.sc.theme.muted)
        self.assertEqual(out.color, bare(self.real.muted))
        self.assertEqual(
            self.resolve("class:rule").color, bare(self.real.border)
        )

    def test_the_bytes_written_change_on_a_switch(self):
        render.console().print(
            f"[{roles.sentinel_theme(self.real).accent}]hello[/]"
        )
        r = self.sc.app.renderer

        def draw():
            async def go():
                r.render(self.sc.app, self.sc.app.layout)

            asyncio.run(go())

        draw()
        first = self.out.getvalue()
        self.assertIn(rgb(self.real.accent), first)
        self.assertNotIn(";2;1;2;", first, "a sentinel reached the terminal")

        day = theme.get("ledger", "day")
        self.sc.restyle(day)
        self.out.seek(0)
        self.out.truncate()
        draw()
        second = self.out.getvalue()
        self.assertIn(rgb(day.accent), second)
        self.assertNotIn(";2;1;2;", second, "a sentinel reached the terminal")


class TheGround(_OnScreen):
    def test_painted_by_default_where_the_terminal_has_the_colours(self):
        with mock.patch.dict(os.environ, {"COLORTERM": "truecolor"}):
            self.assertEqual(
                self.resolve("class:ground").bgcolor, bare(self.real.ground)
            )

    def test_a_painted_ground_brings_its_own_text_colour(self):
        # What draws no colour of its own is the terminal's foreground
        # otherwise
        with mock.patch.dict(os.environ, {"COLORTERM": "truecolor"}):
            self.assertEqual(
                self.resolve("class:ground").color, bare(self.real.text)
            )
            self.sc.set_ground("clear")
            self.assertFalse(self.resolve("class:ground").color)

    def test_clear_paints_nothing(self):
        self.sc.set_ground("clear")
        with mock.patch.dict(os.environ, {"COLORTERM": "truecolor"}):
            self.assertEqual(self.sc.ground_style(), "")

    def test_sixteen_colours_paint_nothing(self):
        with mock.patch.dict(
            os.environ, {"COLORTERM": "", "TERM": "xterm"}, clear=False
        ):
            self.assertEqual(self.sc.ground_style(), "")

    def test_auto_by_default(self):
        self.assertEqual(self.sc._ground, "auto")

    def test_a_theme_fitted_to_the_terminal_paints_nothing(self):
        # `ground auto`: the skin fitted to the reported colour, and no
        # ground under it but the fitted text
        on, why = theme.on_terminal("fool", "#300A24")
        self.assertIsNone(why)
        with mock.patch.dict(os.environ, {"COLORTERM": "truecolor"}):
            self.sc.restyle(on)
            self.assertFalse(self.resolve("class:ground").bgcolor)
            self.assertEqual(self.resolve("class:ground").color, bare(on.text))

    def test_under_auto_any_other_theme_is_painted(self):
        # Unpainted is a fact about the theme worn, never the mode
        with mock.patch.dict(os.environ, {"COLORTERM": "truecolor"}):
            day = theme.get("ledger", "day")
            self.sc.restyle(day)
            self.assertEqual(
                self.resolve("class:ground").bgcolor, bare(day.ground)
            )

    def test_paint_paints_a_terminal_fit_too(self):
        on, _ = theme.on_terminal("fool", "#300A24")
        with mock.patch.dict(os.environ, {"COLORTERM": "truecolor"}):
            self.sc.restyle(on)
            self.sc.set_ground("paint")
            self.assertEqual(
                self.resolve("class:ground").bgcolor, bare("#300A24")
            )

    def test_the_cards_are_glass(self):
        self.assertEqual(
            self.resolve("class:appr").bgcolor, bare(self.real.status_bg)
        )
        self.assertEqual(
            self.resolve("class:card.rim").color, bare(self.real.rim)
        )
        self.assertEqual(
            self.resolve("class:card.shade").color, bare(self.real.shade)
        )


class TheSinkIsTruecolourWhateverTheOrder(unittest.TestCase):
    def test_a_console_built_before_the_transcript_is_not_kept(self):
        # A console built between the sink and the transcript is built
        # off screen, at the terminal's depth
        tr = Transcript()
        self.addCleanup(render.set_sink, None)
        self.addCleanup(render.set_transcript, None)
        with mock.patch.dict(
            os.environ, {"COLORTERM": "", "TERM": "xterm-256color"}
        ):
            render.set_sink(tr)
            self.assertEqual(render.console().color_system, "256")
            render.set_transcript(tr)
            self.assertEqual(render.console().color_system, "truecolor")


class SessionHandsOutRolesOnlyOnScreen(unittest.TestCase):
    def test_on_screen_it_is_the_sentinel_theme(self):
        real = theme.get("moon", "dusk")
        ns = type("S", (), {"theme": real})()
        tr = Transcript()
        render.set_transcript(tr)
        try:
            got = session_mod.Session.t.fget(ns)
        finally:
            render.set_transcript(None)
        self.assertIs(got, roles.sentinel_theme(real))

    def test_off_screen_it_is_the_real_theme(self):
        # After the screen closes the sink is stdout, and a sentinel
        # there is near-black text on a real terminal.
        real = theme.get("moon", "dusk")
        ns = type("S", (), {"theme": real})()
        self.assertIs(session_mod.Session.t.fget(ns), real)


if __name__ == "__main__":
    unittest.main()
