"""^O and ^R reach everything that is open, not just the newest."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.ui.screen import Transcript  # noqa: E402

CALLS = ("call", "output", "result")


class _Folds(unittest.TestCase):
    def setUp(self):
        self.tr = Transcript()
        self.blocks = []
        for i in range(3):
            self.tr.write(f"prose {i}\n")
            start = self.tr.mark()
            self.tr.write(f"body {i}\n")
            self.blocks.append(self.tr.fold_from(start, "call", f"  call {i}"))
        self.tr.collapse_all("call")

    def state(self):
        return [not b.collapsed for b in self.blocks]  # True == open

    def press(self):
        return self.tr.toggle_folds(CALLS)


class WithNothingOpen(_Folds):
    def test_a_press_opens_the_newest(self):
        self.press()
        self.assertEqual(self.state(), [False, False, True])

    def test_a_second_press_closes_it_again(self):
        self.press()
        self.press()
        self.assertEqual(self.state(), [False, False, False])

    def test_it_alternates(self):
        # The control. A key that opened but could not close would pass
        # the first test and be the bug in the other direction.
        seen = []
        for _ in range(4):
            self.press()
            seen.append(self.state()[2])
        self.assertEqual(seen, [True, False, True, False])


class WithSomethingOlderOpen(_Folds):
    """The reported bug: a block opened by clicking, stuck for good."""

    def test_a_press_closes_what_the_mouse_opened(self):
        self.tr.toggle(self.blocks[0])
        self.assertEqual(self.state(), [True, False, False])
        self.press()
        self.assertEqual(self.state(), [False, False, False])

    def test_it_closes_all_of_them_at_once(self):
        for b in self.blocks:
            self.tr.toggle(b)
        self.assertEqual(self.state(), [True, True, True])
        self.press()
        self.assertEqual(self.state(), [False, False, False])

    def test_then_the_next_press_opens_the_newest(self):
        # Back to a clean screen, and the key still does the ordinary
        # thing afterwards rather than needing a second recovery press.
        self.tr.toggle(self.blocks[0])
        self.press()
        self.press()
        self.assertEqual(self.state(), [False, False, True])

    def test_a_hand_opened_block_is_closed_by_the_key(self):
        # `reopened` protects against AUTOMATION, not against the user.
        self.tr.toggle(self.blocks[1])
        self.assertTrue(self.blocks[1].reopened)
        self.press()
        self.assertTrue(self.blocks[1].collapsed, "reopened outranked a key")

    def test_and_automation_still_leaves_it_alone(self):
        # The control for the rule that is NOT being changed: a tool
        # result landing must not close what somebody just opened.
        self.tr.toggle(self.blocks[1])
        self.tr.collapse_all("call")
        self.assertFalse(
            self.blocks[1].collapsed, "a tool result closed it behind them"
        )


class EachKeyOwnsItsKinds(unittest.TestCase):
    """^R is reasoning; ^O is the tool bodies."""

    def setUp(self):
        self.tr = Transcript()
        start = self.tr.mark()
        self.tr.write("thought\n")
        self.think = self.tr.fold_from(start, "reasoning", "  thinking")
        self.tr.write("x\n")
        start = self.tr.mark()
        self.tr.write("body\n")
        self.call = self.tr.fold_from(start, "call", "  call")
        for b in (self.think, self.call):
            b.collapsed = True

    def test_the_tool_key_leaves_thinking_alone(self):
        self.tr.toggle(self.think)
        self.tr.toggle_folds(CALLS)
        self.assertFalse(self.think.collapsed, "^O closed a thought")

    def test_the_thinking_key_leaves_tool_bodies_alone(self):
        self.tr.toggle(self.call)
        self.tr.toggle_folds(("reasoning",))
        self.assertFalse(self.call.collapsed, "^R closed a tool body")

    def test_a_string_kind_still_works(self):
        self.tr.toggle_folds("reasoning")
        self.assertFalse(self.think.collapsed)


class TheClickIsMappedByTheWindow(unittest.TestCase):
    def build(self):
        tr = Transcript()
        tr.write("prose\n")
        blocks = []
        for i in range(2):
            start = tr.mark()
            tr.write(f"body {i}\nmore {i}\n")
            b = tr.fold_from(start, "call", f"  call {i}")
            b.collapsed = True
            blocks.append(b)
        return tr, blocks

    def lines(self, tr):
        return tr._compose().split("\n")

    def test_it_finds_a_block_on_its_own_row(self):
        tr, blocks = self.build()
        rows = self.lines(tr)
        for want in blocks:
            i = rows.index(want.summary)
            with self.subTest(row=i):
                self.assertIs(tr.block_at_line(i), want)

    def test_prose_is_not_a_block(self):
        tr, _ = self.build()
        self.assertIsNone(tr.block_at_line(self.lines(tr).index("prose")))

    def test_an_open_block_answers_on_its_header_only(self):
        # Clicking the body of an open fold must not close it under the
        # pointer. The header is the handle.
        tr, blocks = self.build()
        tr.toggle(blocks[0])
        rows = self.lines(tr)
        head = rows.index(blocks[0].summary)
        self.assertIs(tr.block_at_line(head), blocks[0])
        self.assertIsNone(tr.block_at_line(head + 1), "the body toggled it")

    def test_an_open_block_shifts_the_one_below_it(self):
        # The mapping has to account for what an expanded block adds,
        # or every fold under an open one is off by its body.
        tr, blocks = self.build()
        tr.toggle(blocks[0])
        rows = self.lines(tr)
        self.assertIs(
            tr.block_at_line(rows.index(blocks[1].summary)), blocks[1]
        )

    def test_out_of_range_is_not_an_error(self):
        # A click below the last row of a short transcript.
        tr, _ = self.build()
        self.assertIsNone(tr.block_at_line(9999))
        self.assertIsNone(tr.block_at_line(-1))

    def test_wide_text_does_not_shift_it(self):
        # The whole reason to ask in content rows: no wrap arithmetic
        # here at all, so there is nothing to measure in the wrong
        # unit.
        tr = Transcript()
        tr.write("読" * 60 + "\n")
        start = tr.mark()
        tr.write("body\n")
        b = tr.fold_from(start, "call", "  call")
        b.collapsed = True
        rows = tr._compose().split("\n")
        self.assertIs(tr.block_at_line(rows.index("  call")), b)


class NothingToFold(unittest.TestCase):
    def test_an_empty_transcript_is_not_an_error(self):
        # ^O on a fresh session, before anything has run.
        Transcript().toggle_folds(CALLS)

    def test_and_it_reports_that_it_did_nothing(self):
        self.assertFalse(Transcript().toggle_folds(CALLS))


if __name__ == "__main__":
    unittest.main()
