"""The chrome tells the truth about the state you are in."""

from __future__ import annotations

import io
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as NS

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.ui import keymap, theme  # noqa: E402
from yvsai.ui.screen import Screen, Transcript  # noqa: E402


class _Screen(unittest.TestCase):
    def setUp(self):
        from prompt_toolkit.application import create_app_session
        from prompt_toolkit.input import create_pipe_input
        from prompt_toolkit.output import DummyOutput

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        pipe = self.enterContext(create_pipe_input())
        self.enterContext(create_app_session(input=pipe, output=DummyOutput()))
        self.screen = Screen(
            theme.get(theme.DEFAULT), str(Path(tmp.name) / "h"), Transcript()
        )
        self.screen.width = lambda: 120

    def press(self, key, buffer=None):
        kb = self.screen.app.key_bindings
        live = [b for b in kb.get_bindings_for_keys((key,)) if b.filter()]
        self.assertTrue(live, f"nothing bound to {key!r}")
        screen = self.screen

        class _Event:
            app = screen.app
            current_buffer = buffer or screen.input.buffer

        live[-1].call(_Event())


class TheFooterKnowsEveryState(_Screen):
    def test_a_question_card_has_its_own_context(self):
        self.screen._ask = []
        self.assertEqual(self.screen.context(), keymap.Ctx.QUESTION)
        keys = {b.key: b.what for b in keymap.footer(keymap.Ctx.QUESTION)}
        self.assertIn("esc", keys)
        self.assertNotIn("interrupt", keys["esc"])

    def test_the_help_overlay_has_its_own_context(self):
        self.screen._help = True
        self.assertEqual(self.screen.context(), keymap.Ctx.HELP)
        keys = {b.key: b.what for b in keymap.footer(keymap.Ctx.HELP)}
        self.assertIn("esc", keys)

    def test_the_slate_does_not_say_ready_under_a_question(self):
        self.screen._ask = []
        label, _ = self.screen._slate_top()
        self.assertNotEqual(label, "Ready")


class CtrlCClosesBeforeItQuits(_Screen):
    def test_a_panel_is_closed_not_the_program(self):
        from prompt_toolkit.keys import Keys

        exited = []
        self.screen.app.exit = lambda *a, **k: exited.append(1)
        self.screen.show_aside("x", "a\nb\nc")
        self.press(Keys.ControlC)
        self.assertIsNone(self.screen._aside)
        self.assertEqual(exited, [])

    def test_the_help_overlay_is_closed_not_the_program(self):
        from prompt_toolkit.keys import Keys

        exited = []
        self.screen.app.exit = lambda *a, **k: exited.append(1)
        self.screen._help = True
        self.press(Keys.ControlC)
        self.assertFalse(self.screen._help)
        self.assertEqual(exited, [])


class TheKeysOverlayFits(_Screen):
    def test_no_description_is_cropped_at_120_columns(self):
        self.screen.height = lambda: 80
        self.screen._help = True
        text = "".join(t for _c, t in self.screen._help_fragments())
        for b in keymap.BINDINGS:
            with self.subTest(key=b.key):
                self.assertIn(b.what, text)


class PanelsFitTheTerminal(_Screen):
    def test_the_aside_never_claims_more_rows_than_exist(self):
        self.screen.height = lambda: 20
        self.screen.show_aside(
            "x", "\n".join(str(i) for i in range(40)), rows=16
        )
        self.assertLessEqual(self.screen._aside_height(), 20 - 6)


class ShiftTabIsQuiet(unittest.TestCase):
    def test_cycling_the_mode_prints_nothing(self):
        from yvsai.commands.tools import apply_mode
        from yvsai.ui import render

        from yvsai.tools import permissions

        buf = io.StringIO()
        self.addCleanup(render.set_sink, render._sink)
        render.set_sink(buf)
        # apply_mode writes the module-level gate; put it back, or
        # every approval test that runs after this one sees yolo and
        # never asks.
        ap = permissions.approvals
        self.addCleanup(setattr, ap, "session_mode", ap.session_mode)
        self.addCleanup(setattr, ap, "session_yolo", ap.session_yolo)
        app = NS(t=theme.get("fool"), settings={})
        apply_mode(app, "plan", quiet=True)
        self.assertEqual(buf.getvalue(), "")
        apply_mode(app, "yolo", quiet=True)
        self.assertEqual(buf.getvalue(), "")


class TheStatusLineNamesTheInvisibleStates(unittest.TestCase):
    def fields(self, **kw):
        from yvsai.core.harness import status_fields

        base = dict(
            model="m",
            ctx_label="32k",
            ctx_pct=10,
            temp_c=None,
            jobs=[],
            yolo=False,
            rag=False,
        )
        base.update(kw)
        return "".join(t for _s, t in status_fields(**base))

    def test_tools_off_is_on_the_line(self):
        self.assertIn("tools off", self.fields(tools_on=False))
        self.assertNotIn("tools off", self.fields(tools_on=True))

    def test_a_running_loop_is_on_the_line(self):
        self.assertIn("loop", self.fields(loop=True))
        self.assertNotIn("loop", self.fields(loop=False))

    def test_the_phone_bridge_is_on_the_line(self):
        self.assertIn("phone", self.fields(telegram=True))


class ShapesNotHues(_Screen):
    def test_a_long_turn_changes_the_clock_glyph(self):
        self.screen.busy = True
        self.screen._spin_elapsed = 25.0
        text = "".join(t for _c, t in self.screen.spinner_fragments())
        self.assertIn("⧗", text)
        self.screen._spin_elapsed = 3.0
        text = "".join(t for _c, t in self.screen.spinner_fragments())
        self.assertNotIn("⧗", text)


class RowsFitTheirPanel(unittest.TestCase):
    def test_a_session_title_is_elided_to_its_column(self):
        # `render.elide`, which is where it lives.
        from yvsai.ui import render

        self.assertLessEqual(len(render.elide("x" * 80, 28)), 28)

    def test_the_loop_field_is_off_for_an_idle_loop(self):
        from yvsai.core.loop import Loop
        from yvsai.ui import status

        app = NS(loop=Loop(), _tg=None)
        self.assertFalse(
            bool(getattr(getattr(app, "loop", None), "active", False))
        )
        src = __import__("inspect").getsource(status.toolbar)
        self.assertIn('"active"', src)


if __name__ == "__main__":
    unittest.main()


class BackgroundWork(_Screen):
    """Background work that is not a turn is named on the BOTTOM bar."""

    def fields(self, **kw):
        from yvsai.core.harness import status_fields

        base = dict(
            model="m",
            ctx_label="32k",
            ctx_pct=10,
            temp_c=None,
            jobs=[],
            yolo=False,
            rag=False,
        )
        base.update(kw)
        return "".join(t for _s, t in status_fields(**base))

    def test_the_word_is_on_the_bar(self):
        self.assertIn("dreaming", self.fields(background="dreaming"))
        self.assertNotIn("dreaming", self.fields(background=""))

    def test_it_sheds_before_the_context_does(self):
        from yvsai.core.harness import _DROP_ORDER

        self.assertTrue(any("☾" in m for m in _DROP_ORDER))
        self.assertLess(
            [i for i, m in enumerate(_DROP_ORDER) if "☾" in m][0],
            _DROP_ORDER.index("°C"),
        )

    def test_the_toolbar_reads_it_off_the_app(self):
        from yvsai.ui import status

        import time as _t
        from types import SimpleNamespace as NS

        app = NS(
            remote=None,
            model=NS(name="m"),
            effective_ctx=lambda: 32000,
            settings={"ctx": 32000},
            ctx_pct=lambda: 10,
            _agents_count=(_t.monotonic(), 0),
            _count_agents=lambda: 0,
            todo=NS(open_count=lambda: 0),
            _tg=None,
            loop=None,
            screen=NS(width=lambda: 100),
            _peers_here=False,
            _background_label="dreaming",
        )
        line = "".join(t for _s, t in status.toolbar(app))
        self.assertIn("dreaming", line)
