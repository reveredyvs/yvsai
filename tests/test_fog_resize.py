"""The band survives a resize."""

from __future__ import annotations

import re
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

_ANSI = re.compile(r"\x1b\[[0-9;]*m")


class RowsRedrawAtTheNewWidth(unittest.TestCase):
    """SetUp stands in for boot: a sink, a width hook, and a Console."""

    def setUp(self):
        from yvsai.ui import render
        from yvsai.ui.screen import Transcript

        self.cols = 100
        render.set_width_hook(lambda: self.cols + 2)
        self.addCleanup(render.set_width_hook, None)
        render.set_sink(Transcript())
        self.addCleanup(render.set_sink, None)

    def build(self, cols):
        from yvsai.ui import fog
        from yvsai.ui.screen import Transcript

        self.at(cols)
        tr = Transcript()
        rows = [
            fog.Row("⧫", "read", "src/yvsai/ui/render.py", "2,106 lines"),
            fog.Row("⧫", "bash", "make test", "21 calls · 20 ✓  1 ✗"),
            fog.Row("✗", "", "", "exit 2"),
        ]
        for r in rows:
            idx = tr.mark()
            tr.write(self.render(r, cols) + "\n")
            tr.remember(idx, r)
        return tr

    def at(self, cols):
        """Move the terminal, the way _status_line does on a resize."""
        from yvsai.ui import render

        self.cols = cols
        render.resized()

    def render(self, row, cols):
        from yvsai.ui import render, theme

        return render.fog_line(row, theme.get(theme.DEFAULT), cols)

    def rebake(self, tr, cols):
        self.at(cols)
        return tr.rebake(cols, self.render)

    def test_every_row_matches_the_new_width(self):
        from yvsai.ui.render import visible_len

        tr = self.build(100)
        self.rebake(tr, 62)
        for idx in tr.sources:
            with self.subTest(idx=idx):
                bare = _ANSI.sub("", tr.lines[idx])
                self.assertEqual(visible_len(bare), 62)

    def test_the_columns_still_line_up(self):
        tr = self.build(100)
        self.rebake(tr, 62)
        at = [
            _ANSI.sub("", tr.lines[i]).index("┆") for i in sorted(tr.sources)
        ]
        self.assertEqual(len(set(at)), 1, f"gutter drifted: {at}")

    def test_widening_works_too(self):
        from yvsai.ui.render import visible_len

        tr = self.build(62)
        self.rebake(tr, 120)
        for idx in tr.sources:
            bare = _ANSI.sub("", tr.lines[idx])
            self.assertEqual(visible_len(bare), 120)

    def test_the_colour_survives(self):
        # A renderer with no colour redraws a correct row in the wrong
        # palette
        tr = self.build(100)
        self.rebake(tr, 62)
        for idx in tr.sources:
            with self.subTest(idx=idx):
                self.assertIn("\x1b[", tr.lines[idx])

    def test_prose_is_left_alone(self):
        from yvsai.ui import fog
        from yvsai.ui.screen import Transcript

        tr = Transcript()
        tr.write("a paragraph of prose that was baked at some other width\n")
        row = fog.Row("⧫", "read", "x", "1 line")
        idx = tr.mark()
        tr.write(self.render(row, 100) + "\n")
        tr.remember(idx, row)
        before = tr.lines[0]
        self.rebake(tr, 62)
        self.assertEqual(tr.lines[0], before)

    def test_it_reports_what_it_changed(self):
        tr = self.build(100)
        self.assertEqual(self.rebake(tr, 62), 3)
        # And a re-bake to the same width is a no-op, so a repaint that
        # calls it every frame costs nothing.
        self.assertEqual(self.rebake(tr, 62), 0)


class SourcesMoveWithTheLines(unittest.TestCase):
    """A source key is an absolute index, exactly as an anchor is."""

    def test_a_front_trim_shifts_them(self):
        from yvsai.ui import fog
        from yvsai.ui.screen import Transcript

        tr = Transcript()
        for _ in range(20):
            tr.write("prose\n")
        row = fog.Row("⧫", "read", "kept.py", "1 line")
        idx = tr.mark()
        tr.write(fog.plain(row, 80) + "\n")
        tr.remember(idx, row)

        tr._shift_anchors(5)
        self.assertNotIn(idx, tr.sources)
        self.assertIn(idx - 5, tr.sources)

    def test_what_scrolled_off_is_dropped(self):
        from yvsai.ui import fog
        from yvsai.ui.screen import Transcript

        tr = Transcript()
        row = fog.Row("⧫", "read", "gone.py", "1 line")
        tr.write(fog.plain(row, 80) + "\n")
        tr.remember(0, row)
        tr._shift_anchors(10)
        self.assertEqual(tr.sources, {})

    def test_clear_empties_them(self):
        # /new. A source pointing into an emptied buffer redraws onto
        # the first rows of the next conversation.
        from yvsai.ui import fog
        from yvsai.ui.screen import Transcript

        tr = Transcript()
        row = fog.Row("⧫", "read", "x", "1 line")
        idx = tr.mark()
        tr.write(fog.plain(row, 80) + "\n")
        tr.remember(idx, row)
        tr.clear()
        self.assertEqual(tr.sources, {})


class TheScreenNoticesAResize(unittest.TestCase):
    """Nothing fires on SIGWINCH here, so the check rides the frame."""

    def setUp(self):
        import tempfile

        from prompt_toolkit.application import create_app_session
        from prompt_toolkit.input import create_pipe_input
        from prompt_toolkit.output import DummyOutput

        from yvsai.ui import render, theme
        from yvsai.ui.screen import Screen, Transcript

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        pipe = self.enterContext(create_pipe_input())
        self.enterContext(create_app_session(input=pipe, output=DummyOutput()))
        self.tr = Transcript()
        self.screen = Screen(
            theme.get(theme.DEFAULT), str(Path(tmp.name) / "h"), self.tr
        )
        self.render = render
        # `lambda: self.screen.width()`, not `self.screen.width`.
        render.set_width_hook(lambda: self.screen.width())
        self.addCleanup(render.set_width_hook, None)

    def a_row(self):
        """A row written exactly as `tool_start` writes one."""
        from yvsai.ui import fog

        row = fog.Row("⧫", "read", "src/yvsai/ui/render.py", "2,106 lines")
        idx = self.tr.mark()
        line = self.render.fog_line(
            row, self.screen.theme, self.render.width()
        )
        self.tr.write(line + "\n")
        self.tr.remember(idx, row)
        return idx

    def test_a_frame_at_a_new_width_redraws_the_rows(self):
        from yvsai.ui.render import visible_len

        self.screen.width = lambda: 100
        idx = self.a_row()
        self.screen.width = lambda: 62
        self.screen._status_line()  # one frame
        self.assertEqual(
            visible_len(_ANSI.sub("", self.tr.lines[idx])),
            self.render.width(),
        )

    def test_a_frame_at_the_same_width_writes_nothing(self):
        # The control.
        self.screen.width = lambda: 80
        self.a_row()
        self.screen._status_line()

        calls = []
        real = self.tr.rebake
        self.tr.rebake = lambda *a, **k: (calls.append(1), real(*a, **k))[1]
        for _ in range(20):
            self.screen._status_line()
        self.assertEqual(calls, [], "re-baked on a frame that did not resize")


if __name__ == "__main__":
    unittest.main()
