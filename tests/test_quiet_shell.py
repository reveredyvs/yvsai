"""A terminal's sink keeps what is said either side of its screen."""

from __future__ import annotations

import io
import unittest
from unittest import mock

from yvsai.ui import render, theme


class _Sink(unittest.TestCase):
    def sink(self, s):
        prev = (render._sink, render._console)
        self.addCleanup(render.set_sink, prev[0])
        render.set_sink(s)
        return s


class AKeptSink(_Sink):
    def test_it_keeps_each_line_said_and_drops_the_blank_ones(self):
        t = theme.get("fool")
        kept = self.sink(render.Kept())
        render.info("first", t)
        render.line("")
        render.warn("second", t)
        self.assertEqual(
            [render.plain_text(x).strip() for x in kept.lines()],
            ["first", "⚠ second"],
        )

    def test_the_control_nothing_said_is_nothing_kept(self):
        kept = self.sink(render.Kept())
        self.assertEqual(kept.lines(), [])


class WhatWasSaidBeforeTheScreen(_Sink):
    def test_is_said_under_the_banner_with_what_boot_held(self):
        import threading

        from yvsai.app import Repl
        from yvsai.ui import banner

        t = theme.get("fool")
        kept = self.sink(render.Kept())
        render.warn("a settings value was dropped", t)

        class App:
            pass

        app = App()
        app.t = t
        app._boot_lock = threading.Lock()
        app._boot_held = []
        app._booting = True
        out = self.sink(io.StringIO())
        with mock.patch("yvsai.app.trace.event") as traced:
            Repl._hold_kept(app, kept)
        self.assertEqual(out.getvalue(), "", "said before the box")
        banner.release_held(app)
        said = render.plain_text(out.getvalue())
        self.assertIn("⚠ a settings value was dropped", said)
        self.assertTrue(
            any(c.args[:1] == ("boot_note",) for c in traced.call_args_list)
        )


class WhatIsSaidAfterTheScreen(_Sink):
    def test_is_traced(self):
        from yvsai.app import Repl

        t = theme.get("fool")
        kept = self.sink(render.Kept())
        render.info("stopped 2 subagent(s)", t)
        with mock.patch("yvsai.app.trace.event") as traced:
            Repl._trace_kept(kept)
        texts = [
            c.kwargs.get("text")
            for c in traced.call_args_list
            if c.args[:1] == ("after_screen",)
        ]
        self.assertEqual(texts, ["stopped 2 subagent(s)"])


if __name__ == "__main__":
    unittest.main()
