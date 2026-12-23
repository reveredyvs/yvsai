"""`banner rule`: the opening screen as one row."""

from __future__ import annotations

import io
import os
import re
import unittest
from unittest import mock

from yvsai.ui import render, theme

_ANSI = re.compile(r"\x1b\[[0-9;]*m")


def _bare(s: str) -> str:
    return _ANSI.sub("", s)


class _App(unittest.TestCase):
    def build(self, cols=100, mode="rule"):
        from yvsai.app import Repl
        from yvsai.ui.screen import Transcript

        class Stub:
            model = None
            remote = None
            models: list = []
            pages_mem = None
            _scope = "github.com/acmecorp/yvsai"
            _session_id = None
            _gpu_line = ""
            _booting = True
            paint_banner = Repl.paint_banner
            repaint_banner = Repl.repaint_banner

            def __init__(self):
                self.transcript = Transcript()
                self.t = theme.get("fool")
                self.settings = {"temperature": 0.7, "banner": mode}

        app = Stub()
        self.cols = [cols]
        prev = (render._sink, render._width_hook, render._transcript)
        self.addCleanup(render.set_transcript, prev[2])
        self.addCleanup(render.set_sink, prev[0])
        self.addCleanup(render.set_width_hook, prev[1])
        env = mock.patch.dict(
            os.environ, {"COLORTERM": "truecolor", "TERM": "xterm-256color"}
        )
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("NO_COLOR", None)
        prev_console, render._console = render._console, None
        self.addCleanup(setattr, render, "_console", prev_console)
        render.set_sink(app.transcript)
        render.set_transcript(app.transcript)
        render.set_width_hook(lambda: self.cols[0])
        return app

    def rows(self, app) -> list[str]:
        return [_bare(x) for x in app.transcript.lines if _bare(x).strip()]


class TheOneRow(_App):
    def test_it_is_one_row_with_the_name_the_scope_and_the_clock(self):
        app = self.build()
        app.paint_banner()
        rows = self.rows(app)
        self.assertEqual(len(rows), 1, rows)
        row = rows[0]
        self.assertTrue(row.startswith("◤━ ✷ yvsai "), row)
        self.assertTrue(row.endswith("━◥"), row)
        self.assertIn("github.com/acmecorp/yvsai · ", row)
        self.assertRegex(row, r"\d\d:\d\d ━◥$")
        self.assertEqual(render.visible_len(row), render.width())

    def test_the_full_banner_is_still_the_default(self):
        # The control: `full` is the box, and the box is many rows.
        app = self.build(cols=122, mode="full")
        app.paint_banner()
        self.assertGreater(len(self.rows(app)), 10)

    def test_what_boot_held_is_said_under_it(self):
        app = self.build()
        app._boot_held = [(render.warn, "hooks.json could not be read")]
        app.paint_banner()
        rows = self.rows(app)
        self.assertTrue(rows[0].startswith("◤"), rows)
        self.assertIn("hooks.json could not be read", rows[1])
        self.assertEqual(app._boot_held, [])
        self.assertFalse(app._booting)

    def test_a_narrow_window_keeps_the_caps_and_drops_the_words(self):
        app = self.build(cols=30)
        app.paint_banner()
        row = self.rows(app)[0]
        self.assertTrue(row.startswith("◤") and row.endswith("◥"), row)
        self.assertLessEqual(render.visible_len(row), render.width())


class ItFollowsTheWindow(_App):
    def redraw(self, app):
        render.resized()
        app.transcript.rebake(
            render.width(),
            lambda row, w: render.rebake_row(row, app.t, w),
        )

    def test_a_resize_redraws_it_at_the_new_width(self):
        app = self.build(cols=100)
        app.paint_banner()
        self.cols[0] = 140
        self.redraw(app)
        row = self.rows(app)[0]
        self.assertEqual(render.visible_len(row), 138)
        self.assertTrue(row.endswith("━◥"), row)

    def test_the_clock_is_the_one_it_was_drawn_with(self):
        app = self.build(cols=100)
        with mock.patch("time.strftime", return_value="07:15"):
            app.paint_banner()
        self.cols[0] = 120
        self.redraw(app)
        self.assertIn("· 07:15 ━◥", self.rows(app)[0])

    def test_a_skin_switch_repaints_it_and_keeps_the_clock(self):
        app = self.build(cols=100)
        with mock.patch("time.strftime", return_value="07:15"):
            app.paint_banner()
        app.t = theme.get("ledger", "day")
        self.assertTrue(app.repaint_banner())
        self.assertIn("· 07:15 ━◥", self.rows(app)[0])
        self.assertTrue(self.rows(app)[0].startswith(f"◤━ {app.t.icon} "))
        # The re-bake holds the new skin's mark, not the old one's.
        self.cols[0] = 120
        self.redraw(app)
        self.assertTrue(self.rows(app)[0].startswith(f"◤━ {app.t.icon} "))

    def test_a_repaint_draws_the_mode_it_was_painted_in(self):
        app = self.build(cols=100)
        app.paint_banner()
        app.settings["banner"] = "full"
        self.assertTrue(app.repaint_banner())
        self.assertEqual(len(self.rows(app)), 1)


class TheColumnIsToldTheBannersWidth(_App):
    """A paint says how wide the side column must leave the transcript for it."""

    def test_each_form_says_what_to_hold_for(self):
        import types

        from yvsai.ui import sidebar

        for mode, cols in (("full", 122), ("rule", 100)):
            with self.subTest(mode=mode):
                app = self.build(cols=cols, mode=mode)
                side = sidebar.Sidebar()
                side.hold_for(7)
                app.screen = types.SimpleNamespace(side=side)
                app.paint_banner()
                self.assertEqual(side.banner_w, 0)


class TheBoxFollowsTheWindow(_App):
    """The box through the real paint and the real repaint: drawn again at each
    width in the layout that fits there, and a skin change after a resize draws
    the box at the width it now has, in the new skin."""

    def setUp(self):
        from yvsai.core import metrics

        for name, value in (
            ("cpu_temp", 55.0),
            ("vram_mib", None),
            ("ram_mib", (8192, 16384)),
            ("cpu_load", (0.5, 8)),
        ):
            p = mock.patch.object(metrics, name, lambda *a, v=value, **k: v)
            p.start()
            self.addCleanup(p.stop)

    def painted(self, cols: int, skin: str) -> list[str]:
        from yvsai.ui.screen import live_rows

        app = self.build(cols=cols, mode="full")
        app.t = theme.get(skin)
        app.paint_banner()
        return live_rows(app.transcript.lines)

    def test_each_width_and_a_skin_after_it(self):
        from yvsai.ui.screen import live_rows

        widths = (60, 95, 140)
        want = {
            (c, s): self.painted(c, s)
            for c in widths
            for s in ("fool", "ledger")
        }
        # Three layouts, so three heights: the redraw is laid over
        # them.
        self.assertGreater(len(want[(140, "fool")]), len(want[(60, "fool")]))
        app = self.build(cols=122, mode="full")
        app.paint_banner()
        for cols in widths:
            with self.subTest(cols=cols):
                self.cols[0] = cols
                render.resized()
                # The width rows are written at, two cells in,
                # as `Screen._reflow` asks it.
                w = render.width()
                with render.drawing_at(w):
                    app.transcript.rebake(
                        w, lambda row, w: render.rebake_row(row, app.t, w)
                    )
                got = live_rows(app.transcript.lines)
                self.assertEqual(got, want[(cols, "fool")])
                app.t = theme.get("ledger")
                self.assertTrue(app.repaint_banner())
                got = live_rows(app.transcript.lines)
                self.assertEqual(got, want[(cols, "ledger")])
                app.t = theme.get("fool")
                self.assertTrue(app.repaint_banner())


class TheSetting(unittest.TestCase):
    def test_it_is_auto_full_compact_or_rule_and_auto_by_default(self):
        from yvsai.core.params import ALL

        p = ALL["banner"]
        self.assertEqual(p.default, "auto")
        self.assertEqual(tuple(p.choices), ("auto", "full", "compact", "rule"))
        self.assertTrue(p.api_key.startswith("_"))  # never on the wire

    def test_set_says_when_it_takes_effect(self):
        from yvsai.commands import config

        out = io.StringIO()

        class App:
            t = theme.get("fool")
            settings = {"banner": "full"}

            def _save_settings(self):
                pass

        prev = render._sink
        self.addCleanup(render.set_sink, prev)
        render.set_sink(out)
        app = App()
        try:
            config.cmd_set(app, "banner rule")
        except Exception as e:  # noqa: BLE001
            self.fail(f"/set banner rule raised {e!r}")
        said = _bare(out.getvalue())
        self.assertEqual(app.settings["banner"], "rule")
        self.assertIn("next start or /new", said)


if __name__ == "__main__":
    unittest.main()


class TheKitIsTakenAgainOnceThePluginsAre(_App):
    """A terminal with a plugin on paints its box while the plugin check is
    held, so the line of what is loaded counted none of the plugins' skills or
    servers."""

    def setUp(self):
        from yvsai.core import metrics

        for name, value in (
            ("cpu_temp", 55.0),
            ("vram_mib", None),
            ("ram_mib", (8192, 16384)),
            ("cpu_load", (0.5, 8)),
        ):
            p = mock.patch.object(metrics, name, lambda *a, v=value, **k: v)
            p.start()
            self.addCleanup(p.stop)

    def text(self, app) -> str:
        from yvsai.ui.screen import live_rows

        return "\n".join(_bare(r) for r in live_rows(app.transcript.lines))

    def test_the_skills_count_is_drawn_again(self):
        from yvsai.store import skills
        from yvsai.ui import banner

        app = self.build(cols=140, mode="full")
        with mock.patch.object(skills.index, "names", lambda: []):
            app.paint_banner()
        self.assertIn("0 skills", self.text(app))
        three = ["a", "b", "c"]
        with mock.patch.object(skills.index, "names", lambda: three):
            self.assertTrue(banner.retake(app))
            self.assertIn("3 skills", self.text(app))
            self.assertNotIn("0 skills", self.text(app))
            # Nothing new is nothing drawn.
            self.assertFalse(banner.retake(app))
        self.cols[0] = 95
        render.resized()
        w = render.width()
        with render.drawing_at(w):
            app.transcript.rebake(
                w, lambda row, w: render.rebake_row(row, app.t, w)
            )
        self.assertIn("3 skills", self.text(app))

    def test_the_control_no_box_painted_is_nothing_to_retake(self):
        from yvsai.ui import banner

        app = self.build(cols=140, mode="full")
        self.assertFalse(banner.retake(app))
