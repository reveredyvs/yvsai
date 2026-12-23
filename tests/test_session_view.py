"""The seam between the turn loop and whatever is drawing it."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from yvsai.core import view  # noqa: E402


class TestNullTurnView(unittest.TestCase):
    def test_mark_is_zero(self):
        self.assertEqual(view.NullTurnView().mark(), 0)

    def test_replace_line_reports_nothing_replaced(self):
        self.assertFalse(view.NullTurnView().replace_line(3, "x"))

    def test_add_block_returns_none(self):
        got = view.NullTurnView().add_block("reasoning", ["a"], "sum")
        self.assertIsNone(got)

    def test_rewind_of_own_checkpoint_reports_nothing_undone(self):
        v = view.NullTurnView()
        self.assertFalse(v.rewind(v.checkpoint()))


class TestNullActivity(unittest.TestCase):
    def test_label_is_writable(self):
        a = view.NullActivity()
        a.label = "Thinking"
        self.assertEqual(a.label, "Thinking")

    def test_tokens_counts_up(self):
        a = view.NullActivity()
        a.tokens += 1
        self.assertEqual(a.tokens, 1)

    def test_start_and_stop_do_not_raise(self):
        a = view.NullActivity()
        a.start()
        a.stop()

    def test_running_tracks_start_and_stop(self):
        """`hold()` asks `sp.running` before restarting an indicator that
        on_tok stopped when tokens began arriving."""
        a = view.NullActivity()
        self.assertFalse(a.running)
        a.start()
        self.assertTrue(a.running)
        a.stop()
        self.assertFalse(a.running)


class TestNoTerminalImports(unittest.TestCase):
    def test_view_module_does_not_import_ui(self):
        """The seam is only a seam if it holds."""
        src = (ROOT / "src/yvsai/core/view.py").read_text()
        self.assertNotIn("yvsai.ui", src)
        self.assertNotIn("prompt_toolkit", src)


class TestTheTurnLoopDrawsThroughSeams(unittest.TestCase):
    """Seven call sites were converted by hand once."""

    def test_the_turn_loop_renders_no_tool_block_directly(self):
        src = (ROOT / "src/yvsai/core/session.py").read_text()
        self.assertNotIn("R.tool_block(", src)
        # The delegating call inside `_tool_block` itself is the one
        # legitimate occurrence, so this counts rather than forbids.
        self.assertEqual(src.count("render.tool_block("), 1)

    def test_the_turn_loop_constructs_no_stream_writer_directly(self):
        src = (ROOT / "src/yvsai/core/session.py").read_text()
        self.assertNotIn("R.StreamWriter(", src)
        self.assertEqual(src.count("render.StreamWriter("), 1)


class TestTranscriptView(unittest.TestCase):
    """The terminal's TurnView is a real Transcript, so the adapter is asserted
    against one rather than against a mock."""

    def test_add_block_lands_in_the_transcript(self):
        from yvsai.ui.adapters import TranscriptView
        from yvsai.ui.screen import Transcript

        t = Transcript()
        t.write("a line\n")
        v = TranscriptView(t)
        block = v.add_block("reasoning", ["thought"], "1.0s")
        self.assertIsNotNone(block)
        self.assertEqual(block.kind, "reasoning")

    def test_rewind_undoes_what_was_written_after_the_checkpoint(self):
        from yvsai.ui.adapters import TranscriptView
        from yvsai.ui.screen import Transcript

        t = Transcript()
        t.write("kept\n")
        v = TranscriptView(t)
        cp = v.checkpoint()
        before = v.mark()
        t.write("discarded\n")
        self.assertGreater(v.mark(), before)
        self.assertTrue(v.rewind(cp))
        self.assertEqual(v.mark(), before)


class TestSpinnerActivity(unittest.TestCase):
    def test_label_reaches_the_spinner(self):
        from yvsai.ui import render
        from yvsai.ui.adapters import SpinnerActivity
        from yvsai.ui.theme import get

        sp = render.Spinner(get("mist"), "thinking")
        a = SpinnerActivity(sp)
        a.label = "Writing"
        self.assertEqual(sp.label, "Writing")


class TestReplUsesTheViewSeam(unittest.TestCase):
    """`_turn` must reach the transcript through `self.view`, or a headless
    session has no way to swap it."""

    def test_turn_loop_makes_no_direct_transcript_calls(self):
        import inspect

        from yvsai.app import Repl

        self.assertNotIn("self.transcript.", inspect.getsource(Repl._turn))

    def test_the_view_is_wired_to_the_transcript(self):
        import inspect

        from yvsai.app import Repl

        src = inspect.getsource(Repl.__init__)
        self.assertIn("TranscriptView(self.transcript)", src)


class TestActivitySeam(unittest.TestCase):
    def test_headless_repl_gets_a_null_activity(self):
        """With no screen there is nothing to draw a spinner on, and a real one
        writing to a closed stdout is a crash rather than silence."""
        from yvsai.app import Repl
        from yvsai.core.view import NullActivity

        r = object.__new__(Repl)
        r.screen = None
        r._activity = None
        act, own = r._make_activity("thinking")
        self.assertIsInstance(act, NullActivity)
        self.assertTrue(own)

    def test_an_existing_indicator_is_reused_and_not_owned(self):
        """Two spinner threads race on_tick and flicker between labels, which
        is what `own` has always guarded against."""
        from yvsai.app import Repl
        from yvsai.core.view import NullActivity

        r = object.__new__(Repl)
        r.screen = None
        existing = NullActivity()
        r._activity = existing
        act, own = r._make_activity("thinking")
        self.assertIs(act, existing)
        self.assertFalse(own)


if __name__ == "__main__":
    unittest.main()
