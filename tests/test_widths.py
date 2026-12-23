"""Every surface, at four widths."""

from __future__ import annotations

import re
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

WIDTHS = (60, 80, 100, 120)
_ANSI = re.compile(r"\x1b\[[0-9;]*m")


def bare(s: str) -> str:
    return _ANSI.sub("", s)


class TheConversationSurface(unittest.TestCase):
    """The question card, the answer bar, a fenced block."""

    def draw(self, cols: int) -> list[str]:
        from yvsai.ui import render, theme
        from yvsai.ui.screen import Transcript

        tr = Transcript()
        self.addCleanup(render.set_sink, render._sink)
        self.addCleanup(render.set_transcript, render._transcript)
        self.addCleanup(render.set_width_hook, render._width_hook)
        self.addCleanup(render.end_batch)
        render.set_sink(tr)
        render.set_transcript(tr)
        render.set_width_hook(lambda: cols + 2)
        t = theme.get(theme.DEFAULT)
        render.user_line("is the glob path bug real? check it properly", t)
        render.tool_start("Read", "src/yvsai/tools/builtin.py", t)
        render.tool_block(
            "Read",
            "src/yvsai/tools/builtin.py",
            "ok",
            t,
            ok=True,
            header_printed=True,
            view={
                "kind": "count",
                "summary": "402 lines",
                "short": "402 lines",
                "items": [],
            },
        )
        render.assistant_open(t)
        sw = render.StreamWriter(t)
        for ch in "yes.\n\n```python\nx = 1\n```\n":
            sw.feed(ch)
        sw.finish()
        return [bare(x) for x in tr._compose().splitlines()]

    def test_no_row_is_wider_than_the_terminal(self):
        from yvsai.ui.render import visible_len

        for cols in WIDTHS:
            with self.subTest(cols=cols):
                for row in self.draw(cols):
                    self.assertLessEqual(
                        visible_len(row), cols, f"{row!r} overruns {cols}"
                    )

    def test_the_card_and_the_fence_span_the_width(self):
        # The control. Cropping every rule to nothing would satisfy the
        # test above and leave a surface with no frame at all.
        from yvsai.ui.render import visible_len

        for cols in WIDTHS:
            with self.subTest(cols=cols):
                ruled = [r for r in self.draw(cols) if "━" in r]
                self.assertTrue(ruled, "no rules drawn at all")
                self.assertTrue(
                    any(visible_len(r) >= cols - 4 for r in ruled),
                    f"every rule is short at {cols}",
                )


class TheSlate(unittest.TestCase):
    def rules(self, cols: int) -> list[str]:
        from yvsai.ui import caps

        return [
            caps.rule(
                caps.CAPS[0],
                "commands",
                "━",
                caps.CAPS[1],
                cols,
                extra="3 matches",
            ),
            caps.rule(caps.CAPS[0], "Ready", "━", caps.CAPS[1], cols),
            caps.rule(
                caps.CAPS[2],
                "DeepSeek-V4-Flash (high) · Manual",
                "━",
                caps.CAPS[3],
                cols,
            ),
            caps.rule(caps.CAPS[2], "", "━", caps.CAPS[3], cols),
        ]

    def test_every_rule_is_exactly_the_width(self):
        from yvsai.ui.render import visible_len

        for cols in WIDTHS:
            for r in self.rules(cols):
                with self.subTest(cols=cols, rule=r[:20]):
                    self.assertEqual(visible_len(r), cols)

    def test_it_holds_with_the_ascii_caps(self):
        from yvsai.ui import caps
        from yvsai.ui.render import visible_len

        self.addCleanup(caps.set_ascii, False)
        caps.set_ascii(True)
        for cols in WIDTHS:
            for r in self.rules(cols):
                with self.subTest(cols=cols):
                    self.assertEqual(visible_len(r), cols)


class TheStatusLine(unittest.TestCase):
    def setUp(self):
        import tempfile

        from prompt_toolkit.application import create_app_session
        from prompt_toolkit.input import create_pipe_input
        from prompt_toolkit.output import DummyOutput

        from yvsai.core.harness import status_fields
        from yvsai.ui import theme
        from yvsai.ui.screen import Screen, Transcript

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        pipe = self.enterContext(create_pipe_input())
        self.enterContext(create_app_session(input=pipe, output=DummyOutput()))
        self.screen = Screen(
            theme.get(theme.DEFAULT), str(Path(tmp.name) / "h"), Transcript()
        )
        self.screen.status = lambda: status_fields(
            model="",
            ctx_label="1M",
            ctx_pct=97,
            temp_c=93.0,
            jobs=[("make", 200.0)],
            yolo=True,
            rag=True,
            agents_running=3,
            todos_open=7,
            scope="webshop",
            budget=max(20, self.screen.width() - 2),
        )

    def test_it_never_writes_the_final_cell(self):
        from yvsai.ui.render import visible_len

        for cols in WIDTHS:
            with self.subTest(cols=cols):
                self.screen.width = lambda c=cols: c
                w = sum(visible_len(t) for _c, t in self.screen._status_line())
                self.assertLessEqual(w, cols - 1)


class TheAside(unittest.TestCase):
    def test_it_never_overruns(self):
        import tempfile

        from prompt_toolkit.application import create_app_session
        from prompt_toolkit.input import create_pipe_input
        from prompt_toolkit.output import DummyOutput

        from yvsai.ui import theme
        from yvsai.ui.render import visible_len
        from yvsai.ui.screen import Screen, Transcript

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        pipe = self.enterContext(create_pipe_input())
        self.enterContext(create_app_session(input=pipe, output=DummyOutput()))
        sc = Screen(
            theme.get(theme.DEFAULT), str(Path(tmp.name) / "h"), Transcript()
        )
        for cols in WIDTHS:
            with self.subTest(cols=cols):
                sc.width = lambda c=cols: c
                sc.show_aside("qq · not saved", "word " * 200)
                text = "".join(t for _s, t in sc._aside_fragments())
                for row in text.split("\n"):
                    self.assertLessEqual(visible_len(row), cols, repr(row))


if __name__ == "__main__":
    unittest.main()


class ThePanelIsTheFifthSurface(unittest.TestCase):
    LONG = "x" * 400
    WIDTHS = (50, 60, 70, 80, 100, 120)

    def screen(self, cols):
        import tempfile

        from prompt_toolkit.application import create_app_session
        from prompt_toolkit.input import create_pipe_input
        from prompt_toolkit.output import DummyOutput

        from yvsai.ui import render, theme
        from yvsai.ui.screen import Screen, Transcript

        pipe = self.enterContext(create_pipe_input())
        self.enterContext(create_app_session(input=pipe, output=DummyOutput()))
        sc = Screen(
            theme.get(theme.DEFAULT),
            str(Path(tempfile.mkdtemp()) / "h"),
            Transcript(),
        )
        sc.width = lambda: cols
        prev = render._width_hook
        render.set_width_hook(lambda: cols)
        self.addCleanup(render.set_width_hook, prev)
        return sc

    def drawn(self, sc):
        from yvsai.ui.render import visible_len

        return [
            visible_len(ln)
            for ln in "".join(t for _c, t in sc._aside_fragments()).split("\n")
        ]

    def test_a_reading_panel_crops(self):
        for cols in self.WIDTHS:
            with self.subTest(cols=cols):
                sc = self.screen(cols)
                sc.show_aside("t", f"  {self.LONG}\n  short", wrap=False)
                self.assertLessEqual(max(self.drawn(sc)), cols)

    def test_a_tabbed_panel_crops(self):
        for cols in self.WIDTHS:
            with self.subTest(cols=cols):
                sc = self.screen(cols)
                sc.show_aside(
                    "t",
                    "",
                    rows=8,
                    wrap=False,
                    tabs=[("a", [f"  {self.LONG}"]), ("b", ["  short"])],
                )
                self.assertLessEqual(max(self.drawn(sc)), cols)

    def test_it_still_crops_after_switching_views(self):
        # The offset and the rows are replaced on a switch, so a crop
        # applied only at construction has to survive that.
        for cols in (50, 80):
            with self.subTest(cols=cols):
                sc = self.screen(cols)
                sc.show_aside(
                    "t",
                    "",
                    rows=8,
                    wrap=False,
                    tabs=[("a", ["  short"]), ("b", [f"  {self.LONG}"])],
                )
                sc._aside_tab(1)
                self.assertLessEqual(max(self.drawn(sc)), cols)

    def test_a_long_title_does_not_push_the_rule_out(self):
        sc = self.screen(50)
        sc.show_aside("a-very-long-panel-title-indeed" * 3, "  a", wrap=False)
        self.assertLessEqual(max(self.drawn(sc)), 50)

    def test_the_control(self):
        # A panel cropped to nothing would pass every assertion above.
        sc = self.screen(80)
        sc.show_aside("t", "  visible", wrap=False)
        self.assertIn("visible", "".join(t for _c, t in sc._aside_fragments()))
