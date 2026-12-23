from __future__ import annotations

import unittest

from yvsai.ui.screen import Transcript


def shown(t: Transcript) -> str:
    """The text the renderer would actually paint, cache and all."""
    return "".join(txt for _style, txt in t.formatted())


class RewindingAStreamedReply(unittest.TestCase):
    def setUp(self):
        self.t = Transcript()

    def test_it_removes_what_was_written_after_the_mark(self):
        self.t.write("the question\n")
        m = self.t.checkpoint()
        self.t.write("half an answer that never arriv")
        self.assertTrue(self.t.rewind(m))
        self.assertEqual(self.t.lines, ["the question", ""])

    def test_what_came_before_is_untouched(self):
        self.t.write("line one\nline two\n")
        before = list(self.t.lines)
        m = self.t.checkpoint()
        self.t.write("gone\ngone\n")
        self.t.rewind(m)
        self.assertEqual(self.t.lines, before)

    def test_a_stream_that_began_mid_line_leaves_that_line_as_it_was(self):
        """The open trailing line is the one `write()` concatenates into, so a
        mark that ignored the column would leave a fragment behind."""
        self.t.write("answer: ")
        m = self.t.checkpoint()
        self.t.write("forty-two and then the socket closed")
        self.t.rewind(m)
        self.assertEqual(self.t.lines, ["answer: "])

    def test_rewinding_to_an_empty_buffer_works(self):
        m = self.t.checkpoint()
        self.t.write("everything\nthere is\n")
        self.t.rewind(m)
        self.assertEqual(self.t.lines, [])

    def test_it_can_be_written_to_again_afterwards(self):
        """The point of the exercise: the retry prints over the top."""
        self.t.write("q\n")
        m = self.t.checkpoint()
        self.t.write("first attempt")
        self.t.rewind(m)
        self.t.write("second attempt")
        self.assertEqual(self.t.lines, ["q", "second attempt"])

    def test_rewinding_twice_to_the_same_mark_is_harmless(self):
        self.t.write("q\n")
        m = self.t.checkpoint()
        self.t.write("x")
        self.t.rewind(m)
        self.assertTrue(self.t.rewind(m))
        self.assertEqual(self.t.lines, ["q", ""])


class BlocksGoWithIt(unittest.TestCase):
    """A folded reasoning block written during the discarded attempt has to go
    too, or the next attempt's thinking lands beside a ghost of the last one.
    """

    def setUp(self):
        self.t = Transcript()

    def test_a_block_added_after_the_mark_is_dropped(self):
        self.t.write("q\n")
        m = self.t.checkpoint()
        self.t.add_block("tool", ["ran something"], "a tool")
        self.assertTrue(self.t.blocks)
        self.t.rewind(m)
        self.assertEqual(self.t.blocks, {})

    def test_a_block_anchored_above_the_mark_still_goes(self):
        """`add_block()` reuses an empty trailing line as its anchor, so a
        block created after the checkpoint can sit at an index below it."""
        self.t.write("q\n")  # leaves an empty open line
        m = self.t.checkpoint()
        b = self.t.add_block("tool", ["x"], "s")
        self.assertLess(b.anchor, m.lines)
        self.t.rewind(m)
        self.assertEqual(self.t.blocks, {})

    def test_a_block_from_before_the_mark_survives(self):
        """The control."""
        self.t.add_block("tool", ["earlier"], "earlier tool")
        m = self.t.checkpoint()
        self.t.write("discarded\n")
        self.t.rewind(m)
        self.assertEqual(len(self.t.blocks), 1)

    def test_a_folded_reasoning_block_is_dropped(self):
        self.t.write("q\n")
        m = self.t.checkpoint()
        start = len(self.t.lines)
        self.t.write("thinking hard\nand harder\n")
        self.t.fold_from(start, "reasoning", "thought")
        self.t.rewind(m)
        self.assertEqual(self.t.blocks, {})
        self.assertEqual(self.t.lines, ["q", ""])


class WhenItMustDecline(unittest.TestCase):
    """An anchor is an absolute index into `lines`, so a trim from the front
    moves every one of them."""

    def test_a_trim_since_the_mark_refuses_the_rewind(self):
        t = Transcript(max_lines=50)
        m = t.checkpoint()
        for i in range(200):
            t.write(f"line {i}\n")
        self.assertFalse(t.rewind(m))

    def test_and_leaves_the_buffer_exactly_as_it_was(self):
        t = Transcript(max_lines=50)
        m = t.checkpoint()
        for i in range(200):
            t.write(f"line {i}\n")
        before = list(t.lines)
        t.rewind(m)
        self.assertEqual(t.lines, before)


class TheRenderCacheIsInvalidated(unittest.TestCase):
    """Rows above `_pfx_n` are baked once and reused every frame."""

    def setUp(self):
        self.t = Transcript()

    def test_the_composed_text_no_longer_holds_what_was_removed(self):
        self.t.write("keep this\n")
        self.t.formatted()  # bake
        m = self.t.checkpoint()
        self.t.write("REMOVE THIS\n")
        self.t.formatted()  # bake again, now including it
        self.t.rewind(m)
        self.assertNotIn("REMOVE THIS", shown(self.t))

    def test_and_what_was_kept_is_still_there(self):
        self.t.write("keep this\n")
        m = self.t.checkpoint()
        self.t.write("remove this\n")
        self.t.formatted()
        self.t.rewind(m)
        self.assertIn("keep this", shown(self.t))
