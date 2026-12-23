"""While it thinks, one row says so and counts."""

from __future__ import annotations

import re
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.ui import render, theme  # noqa: E402

_ANSI = re.compile(r"\x1b\[[0-9;]*m")

T = theme.get("fool")


def bare(s: str) -> str:
    return _ANSI.sub("", s)


class TheLiveRow(unittest.TestCase):
    def test_it_names_what_is_happening(self):
        # `Think`, because VERB_W is 7 and `Thinking` is eight cells
        row = bare(render.think_live(0.4, T, 80))
        self.assertIn("Think", row)
        self.assertNotIn("Thinkin ", row)

    def test_it_carries_the_clock(self):
        self.assertIn("0.4s", bare(render.think_live(0.4, T, 80)))
        self.assertIn("12.4s", bare(render.think_live(12.4, T, 80)))

    def test_it_is_a_rail_row_like_every_other(self):
        # The band is one column. A think that draws itself in some
        # other vocabulary is the `⤷ ✓` second-vocabulary bug the
        # turn-as-one- band pass removed.
        self.assertIn("┆", bare(render.think_live(1.0, T, 80)))
        self.assertEqual(
            render.visible_len(bare(render.think_live(1.0, T, 80))), 80
        )

    def test_with_no_text_yet_it_says_so(self):
        row = bare(render.think_live(3.0, T, 80))
        self.assertIn("…", row)
        self.assertEqual(row.count("✵"), 1)

    def test_it_says_the_newest_line_of_the_thought(self):
        row = bare(render.think_live(3.0, T, 80, "I should read the config."))
        self.assertIn("I should read the config.", row)
        self.assertEqual(render.visible_len(row), 80)

    def test_a_long_line_is_cut_on_a_word_inside_the_row(self):
        text = "I am weighing " + "several careful options " * 20
        for cols in (60, 80, 120):
            with render.drawing_at(cols):
                row = bare(render.think_live(3.0, T, cols, text))
            self.assertEqual(render.visible_len(row), cols, row)
            self.assertIn("I am weighing", row)
            # Cut on a word: what stands before the ellipsis is
            # whole words of the thought.
            head = row.split("✵", 1)[1].split("Think", 1)[1].split("…")[0]
            self.assertTrue(text.startswith(head.strip()), head)

    def test_it_matches_the_fold_row_it_becomes(self):
        # Same width, same rail, same mark
        live = bare(render.think_live(12.4, T, 80))
        done = bare(
            render.think_row(["I should read the config."], 12.4, T, 80)
        )
        self.assertEqual(render.visible_len(live), render.visible_len(done))
        self.assertEqual(live.index("✵"), done.index("✵"))
        self.assertTrue(live.rstrip().endswith("⋯"), live[-12:])
        self.assertTrue(done.rstrip().endswith("⋯"), done[-12:])


class WhatIsOnScreenWhileItThinks(unittest.TestCase):
    """Driven through `_paint_thinking`, which is what the stream calls."""

    def paint(self, on: bool, elapsed: float = 2.5, rows: int = 1):
        from yvsai.app import Repl
        from yvsai.ui.screen import Transcript

        app = Repl.__new__(Repl)
        app.theme = theme.get("fool")
        app.settings = {"stream_thinking": on}
        app.transcript = Transcript()
        prev = render._transcript, render._sink
        render.set_transcript(app.transcript)
        render.set_sink(app.transcript)
        self.addCleanup(render.set_sink, prev[1])
        self.addCleanup(render.set_transcript, prev[0])
        for _ in range(rows):
            app.transcript.write("\n")
        reason = {"lines": ["a secret plan"], "open": "and more of it"}
        Repl._paint_thinking(app, 0, reason, elapsed)
        return "".join(app.transcript.lines)

    def test_off_the_row_is_still_drawn(self):
        # The reported bug. "Nothing is shown" must not be the answer
        # to "do not show me the text".
        painted = bare(self.paint(False))
        self.assertIn("Think", painted)
        self.assertIn("2.5s", painted)

    def test_off_the_row_carries_the_newest_line_and_no_window(self):
        # The row says the line arriving now; the three-row window of
        # earlier lines is still `stream_thinking`'s, off by default.
        painted = bare(self.paint(False))
        self.assertIn("and more of it", painted)
        self.assertNotIn("secret plan", painted)

    def test_on_the_text_comes_back_under_it(self):
        painted = bare(self.paint(True, rows=1 + 3))
        self.assertIn("Think", painted)
        self.assertIn("secret plan", painted)

    def test_the_clock_moves(self):
        # A row that says "Thinking" and never changes is the hang it
        # exists to rule out
        self.assertIn("0.3s", bare(self.paint(False, elapsed=0.3)))
        self.assertIn("9.9s", bare(self.paint(False, elapsed=9.9)))


class TheTurnLoopReservesWhatItPaints(unittest.TestCase):
    """How many rows `on_reason` claims, and how many `fold` gives back."""

    def source(self):
        import inspect

        from yvsai.core import session

        return inspect.getsource(session)

    def test_the_reserved_count_is_recorded_not_recomputed(self):
        src = self.source()
        self.assertIn('think["rows"]', src)

    def test_the_fold_drops_what_was_reserved(self):
        src = self.source()
        at = src.index("Drop the live window")
        self.assertIn(
            'think["rows"]',
            src[at : at + 400],
            "the fold drops a fixed count, not the one that was claimed",
        )


class TheHeadlessNoOpTracksTheOverride(unittest.TestCase):
    """`Session._paint_thinking` is a seam, and a seam has a signature."""

    def test_the_two_signatures_match(self):
        import inspect

        from yvsai.app import Repl
        from yvsai.core.session import Session

        self.assertEqual(
            inspect.signature(Session._paint_thinking),
            inspect.signature(Repl._paint_thinking),
        )

    def test_the_turn_loop_can_call_the_no_op(self):
        # The control, against the signatures being equal and both
        # wrong. This is the call `on_reason` makes, with the arguments
        # it makes it with.
        from yvsai.core.session import Session

        app = Session.__new__(Session)
        self.assertIsNone(
            Session._paint_thinking(app, 0, {"lines": [], "open": ""}, 1.5)
        )


if __name__ == "__main__":
    unittest.main()


class TheNewestLine(unittest.TestCase):
    """What the live row quotes: the sentence arriving now, from the open line
    where it has words, else the last line that ended."""

    def test_the_open_line_wins(self):
        self.assertEqual(
            render.think_latest(["Old line."], "New thought here"),
            "New thought here",
        )

    def test_a_finished_line_when_nothing_is_open(self):
        self.assertEqual(
            render.think_latest(["First.", "Second line."], "  "),
            "Second line.",
        )

    def test_the_last_sentence_of_a_long_line(self):
        self.assertEqual(
            render.think_latest(
                [], "I read the file. Now I am planning the levels."
            ),
            "Now I am planning the levels.",
        )

    def test_a_sentence_just_begun_keeps_the_one_before(self):
        # A fragment of a word or two would flicker on the row as each
        # new sentence starts; the finished one stands until it grows.
        self.assertEqual(
            render.think_latest([], "I read the file. Now"),
            "I read the file.",
        )

    def test_nothing_yet(self):
        self.assertEqual(render.think_latest([], ""), "")
