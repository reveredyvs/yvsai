from __future__ import annotations

import re
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

# Colour, and the zero-width escapes a row may carry which take no cell either.
_ANSI = re.compile(r"\x1b\[[0-9;]*m|\x01[^\x01\x02]*\x02")


class _Stats:
    elapsed_s = 17.2
    completion_tokens = 1204


PARA = (
    "The permission mode is now yolo, which means shell commands and "
    "file writes run without asking first, and that is a standing "
    "instruction rather than a thing to report back to anybody."
)


class _Frame(unittest.TestCase):
    """A real Screen over a real Transcript, resized by moving width()."""

    def setUp(self):
        from prompt_toolkit.application import create_app_session
        from prompt_toolkit.input import create_pipe_input
        from prompt_toolkit.output import DummyOutput

        from yvsai.ui import render, theme
        from yvsai.ui.screen import Screen, Transcript

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        pipe = self.enterContext(create_pipe_input())
        self.enterContext(create_app_session(input=pipe, output=DummyOutput()))

        self.render = render
        self.theme = theme.get(theme.DEFAULT)
        self.tr = Transcript()
        self.screen = Screen(self.theme, str(Path(tmp.name) / "h"), self.tr)
        # Captured BEFORE anything is installed.
        prev = (render._width_hook, render._sink, render._transcript)
        self.addCleanup(render.set_transcript, prev[2])
        self.addCleanup(render.set_sink, prev[1])
        self.addCleanup(render.set_width_hook, prev[0])

        self.cols = 120
        # The lambda is assigned BEFORE the hook is taken, so the hook
        # holds it and reads `self.cols` live.
        self.screen.width = lambda: self.cols
        render.set_width_hook(self.screen.width)
        render.set_sink(self.tr)
        render.set_transcript(self.tr)
        render.end_batch()
        self.addCleanup(render.end_batch)
        render._prev_group = None

    def resize(self, cols: int) -> None:
        self.cols = cols
        self.screen._status_line()  # one frame at the new size

    def a_fog_row(self) -> int:
        """One rail row, written the way `tool_start` writes it."""
        from yvsai.ui import fog

        row = fog.Row("⧫", "Read", "/home/sam/yvsai/pyproject.toml", "1-12")
        idx = self.tr.mark()
        self.tr.write(
            self.render.fog_line(row, self.theme, self.render.width()) + "\n"
        )
        self.tr.remember(idx, row)
        return idx


class TheWholeBandLandsInOneColumn(_Frame):
    """The complaint this whole pass came from, after a resize."""

    def a_turn(self):
        self.render.user_line("do it", self.theme, False)
        for ok in (True, True, False):
            self.render.tool_start(
                "Bash", "ls -la /home/sam/yvsai", self.theme
            )
            self.render.tool_block(
                "Bash",
                "ls -la /home/sam/yvsai",
                "r",
                self.theme,
                ok=ok,
                header_printed=True,
                view=None,
            )
        self.render.turn_footer(self.theme, _Stats())

    def rail_rows(self):
        out = []
        for line in self.tr._compose().split("\n"):
            bare = _ANSI.sub("", line)
            if "┆" in bare:
                out.append(bare)
        return out

    def test_every_rail_row_ends_in_the_same_column(self):
        self.a_turn()
        self.resize(62)
        rows = self.rail_rows()
        self.assertTrue(rows, "no band was drawn at all")
        got = {self.render.visible_len(r) for r in rows}
        self.assertEqual(
            got,
            {self.render.width()},
            f"rows of {sorted(got)} cells in one band at "
            f"{self.render.width()}",
        )

    def test_the_footer_is_one_of_them(self):
        self.a_turn()
        self.resize(62)
        self.assertTrue(
            any("Turn" in r for r in self.rail_rows()),
            "the turn footer is not in the band",
        )


class TheUserCardIsRuledToTheNewWidth(_Frame):
    """The card round your own turn."""

    def a_card(self):
        first = len(self.tr.lines)
        self.render.user_line("do the thing", self.theme, False)
        return [
            i
            for i in range(first, len(self.tr.lines))
            if set(_ANSI.sub("", self.tr.lines[i]).strip()) & set("━─")
        ]

    def test_both_rules_follow_the_resize(self):
        rules = self.a_card()
        self.assertEqual(len(rules), 2, "expected a top and a bottom rule")
        self.resize(62)
        for i in rules:
            with self.subTest(line=i):
                self.assertEqual(
                    self.render.visible_len(_ANSI.sub("", self.tr.lines[i])),
                    self.render.width(),
                )

    def test_widening_reaches_the_edge_too(self):
        rules = self.a_card()
        self.resize(158)
        for i in rules:
            with self.subTest(line=i):
                self.assertEqual(
                    self.render.visible_len(_ANSI.sub("", self.tr.lines[i])),
                    self.render.width(),
                )

    def test_the_clock_is_the_one_it_was_drawn_with(self):
        # The control.
        rules = self.a_card()
        was = _ANSI.sub("", self.tr.lines[rules[0]])
        stamp = re.search(r"\d\d:\d\d", was)
        self.assertIsNotNone(stamp, was)
        self.resize(62)
        self.assertIn(stamp.group(), self.tr.lines[rules[0]])

    def test_what_you_typed_is_wrapped_again(self):
        from yvsai.ui.screen import live_rows

        said = " ".join(f"word{i}" for i in range(40))
        self.render.user_line(said, self.theme, False)
        self.resize(62)
        rows = [_ANSI.sub("", r) for r in live_rows(self.tr.lines)]
        body = [r for r in rows if "word" in r]
        self.assertGreater(len(body), 3)
        self.assertTrue(all(len(r) <= 62 for r in body), body)
        self.assertTrue(all(r.startswith("  word") for r in body), body)
        self.assertEqual(" ".join(r.strip() for r in body), said)


class TheBandKeepsItsColour(_Frame):
    def test_a_resize_does_not_strip_the_ansi(self):
        idx = self.a_fog_row()
        before = len(_ANSI.findall(self.tr.lines[idx]))
        self.assertGreater(before, 0, "the row was never coloured to start")
        self.resize(62)
        self.assertGreater(
            len(_ANSI.findall(self.tr.lines[idx])),
            0,
            "the resize re-baked through a renderer with no colour",
        )

    def test_and_the_row_still_says_what_it_said(self):
        # The control.
        idx = self.a_fog_row()
        self.resize(62)
        self.assertIn("Read", _ANSI.sub("", self.tr.lines[idx]))


class RowsRedrawAtTheWidthTheyWereWrittenAt(_Frame):
    def test_the_rebake_uses_the_render_width_not_the_terminal(self):
        from yvsai.ui.render import visible_len

        idx = self.a_fog_row()
        self.resize(62)
        bare = _ANSI.sub("", self.tr.lines[idx])
        self.assertEqual(
            visible_len(bare),
            self.render.width(),
            "re-baked at the terminal width; rows are drawn two cells in",
        )

    def test_a_row_written_after_the_resize_is_the_same_width(self):
        # What the user sees: one band, all of it ending in one column.
        old = self.a_fog_row()
        self.resize(62)
        new = self.a_fog_row()
        from yvsai.ui.render import visible_len

        self.assertEqual(
            visible_len(_ANSI.sub("", self.tr.lines[old])),
            visible_len(_ANSI.sub("", self.tr.lines[new])),
        )


class TheRendererFollowsTheTerminal(_Frame):
    """Rich crops at the Console's width, and the Console is built once."""

    def test_widening_the_terminal_widens_what_is_drawn(self):
        from yvsai.ui import fog

        self.a_fog_row()
        self.resize(158)
        row = fog.Row("⧫", "Read", "/home/sam/yvsai/pyproject.toml", "1-12")
        line = self.render.fog_line(row, self.theme, self.render.width())
        self.assertEqual(
            self.render.visible_len(_ANSI.sub("", line)),
            self.render.width(),
            "rich cropped at the width it was built with",
        )

    def test_narrowing_still_works(self):
        from yvsai.ui import fog

        self.a_fog_row()
        self.resize(62)
        row = fog.Row("⧫", "Read", "/home/sam/yvsai/pyproject.toml", "1-12")
        line = self.render.fog_line(row, self.theme, self.render.width())
        self.assertEqual(
            self.render.visible_len(_ANSI.sub("", line)),
            self.render.width(),
        )

    def test_a_rebaked_row_widens_too(self):
        # The two halves together: the re-bake asks for the new width
        # and the renderer has to be able to give it.
        idx = self.a_fog_row()
        self.resize(158)
        self.assertEqual(
            self.render.visible_len(_ANSI.sub("", self.tr.lines[idx])),
            self.render.width(),
        )


class AFoldedHeadRedrawsToo(_Frame):
    """The row you actually see, once a tool call has landed."""

    def a_folded_head(self):
        idx = self.a_fog_row()
        blk = self.tr.fold_from(idx, "call", self.tr.lines[idx])
        self.assertEqual(blk.anchor, idx, "the fold moved the anchor")
        return idx, blk

    def test_the_summary_follows_the_resize(self):
        _, blk = self.a_folded_head()
        self.resize(62)
        self.assertEqual(
            self.render.visible_len(_ANSI.sub("", blk.render())),
            self.render.width(),
            "the folded head kept the width it was folded at",
        )

    def test_what_is_on_screen_is_the_new_width(self):
        idx, _ = self.a_folded_head()
        self.resize(62)
        rows = self.tr._compose().split("\n")
        self.assertEqual(
            self.render.visible_len(_ANSI.sub("", rows[idx])),
            self.render.width(),
        )

    def test_an_open_block_keeps_its_header_too(self):
        # The control on the other state.
        _, blk = self.a_folded_head()
        blk.collapsed = False
        self.resize(62)
        head = blk.render().split("\n")[0]
        self.assertLessEqual(
            self.render.visible_len(_ANSI.sub("", head)),
            self.render.width(),
        )


class AReasoningBodyRewraps(_Frame):
    """A folded thought opened after a resize reads at the new width."""

    def a_thought(self):
        # Built the way `on_reason` builds it: the body is the source
        # wrapped at the width of the moment, and both go in.
        body = self.render.think_body([PARA], self.render.width())
        return self.tr.add_block(
            "reasoning",
            body,
            "┆ ✵ Think  the permission mode… 4.2s ⋯",
            source=[PARA],
        )

    def rows(self, blk):
        # Opened, as the class says: a resize draws a folded body again
        # when it is opened (`Transcript._freshen`).
        if blk.collapsed:
            self.tr.toggle(blk)
        return [_ANSI.sub("", r) for r in blk.lines]

    def test_narrowing_re_wraps_the_body(self):
        blk = self.a_thought()
        self.resize(62)
        for row in self.rows(blk):
            self.assertLessEqual(
                len(row),
                self.render.width(),
                "baked at the old width; the terminal will break it "
                "mid-word, which is the bug think_body exists to fix",
            )

    def test_widening_re_wraps_it_too(self):
        self.cols = 62
        blk = self.a_thought()
        narrow = len(blk.lines)
        self.resize(140)
        self.assertLess(
            len(self.rows(blk)),
            narrow,
            "the body did not reflow when widened",
        )

    def test_the_words_all_survive_the_reflow(self):
        # Re-wrapping from wrapped text would lose the spaces at the
        # old line breaks, or double them. Wrapping from the source
        # cannot.
        blk = self.a_thought()
        self.resize(62)
        joined = " ".join(r.strip() for r in self.rows(blk))
        self.assertEqual(joined.split(), PARA.split())

    def test_a_call_block_is_left_alone(self):
        # The control. A tool's body is a rendered view, not prose.
        blk = self.tr.add_block(
            "call", ["  1 | a very long line of somebody's actual file"], "x"
        )
        before = list(blk.lines)
        self.resize(62)
        self.assertEqual(blk.lines, before)

    def test_the_turn_loop_hands_the_source_over(self):
        # Everything above builds the block the way `on_reason` does.
        # If `on_reason` stops doing it, every one of them still passes
        # and the salad comes back.
        import inspect

        from yvsai.core import session

        src = inspect.getsource(session)
        # On a pattern rather than on exact indentation: a reformat
        # must make this FAIL, not raise ValueError from a missing
        # substring.
        m = re.search(r'add_block\(\s*"reasoning"', src)
        self.assertIsNotNone(m, "the reasoning block is not created here")
        self.assertIn(
            "source=",
            src[m.start() : m.start() + 900],
            "the reasoning block is created without its unwrapped text",
        )


if __name__ == "__main__":
    unittest.main()
