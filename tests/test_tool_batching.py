"""Consecutive calls of one tool share a head line."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.ui import render, theme  # noqa: E402
from yvsai.ui.screen import Transcript  # noqa: E402


class Batching(unittest.TestCase):
    def setUp(self):
        # The real Transcript, not a stub.
        self.tr = Transcript()
        self.prev = render._width_hook, render._transcript, render._sink
        render.set_width_hook(lambda: 82)
        render.set_transcript(self.tr)
        render.set_sink(self.tr)
        render.end_batch()
        self.addCleanup(self.restore)
        self.t = theme.get("fool")

    def restore(self):
        hook, tr, sink = self.prev
        render.set_width_hook(hook)
        render.set_transcript(tr)
        render.set_sink(sink)
        render.end_batch()

    def call(self, display, header, view, ok=True):
        render.tool_start(display, header, self.t)
        render.tool_block(
            display,
            header,
            "result",
            self.t,
            ok=ok,
            elapsed="0.1s",
            header_printed=True,
            view=view,
        )

    def printed(self) -> str:
        """Everything on screen AND everything a fold holds."""
        # _compose() is what is ON screen: block summaries spliced in
        # at their anchors.
        parts = [self.tr._compose()]
        for b in self.tr.blocks.values():
            parts.extend(b.lines)
        return "\n".join(parts)

    def finish(self):
        """End the turn, as a real one does when the answer begins."""
        render.assistant_open(self.t)

    def read(self, name):
        return {"kind": "count", "summary": name, "short": name, "items": []}

    def test_one_call_reads_exactly_as_it_did(self):
        # The control. Batching must be invisible until there is a
        # batch.
        self.call("Read", "a.py", self.read("40 lines"))
        heads = [ln for ln in self.printed().splitlines() if "Read" in ln]
        self.assertEqual(len(heads), 1)
        self.assertIn("a.py", self.printed())

    def test_three_calls_of_one_tool_share_a_head(self):
        for p in ("a.py", "b.py", "c.py"):
            self.call("Read", p, self.read("40 lines"))
        printed = self.printed()
        self.assertEqual(
            printed.count("Read"), 1, "the tool is named more than once"
        )

    def test_repeated_calls_of_one_argument_are_counted(self):
        # The count appears when the ARGUMENT repeats, not merely when
        # the tool does. Three reads of three files are three facts and
        # each keeps its row.
        for _ in range(3):
            self.call("Read", "a.py", self.read("40 lines"))
        head = next(
            (ln for ln in self.printed().splitlines() if "Read" in ln), ""
        )
        self.assertTrue(head, f"no head row: {self.printed()!r}")
        self.assertIn("3", head)

    def test_distinct_arguments_are_not_counted_away(self):
        # The control.
        for p in ("a.py", "b.py", "c.py"):
            self.call("Read", p, self.read("40 lines"))
        self.finish()
        printed = self.printed()
        for p in ("a.py", "b.py", "c.py"):
            self.assertIn(p, printed)

    def test_no_multiplication_sign(self):
        # × is ambiguous width. The count is a word.
        for p in ("a.py", "b.py"):
            self.call("Read", p, self.read("40 lines"))
        self.assertNotIn("×", self.printed())

    def test_every_call_keeps_its_own_subject(self):
        for p in ("a.py", "b.py", "c.py"):
            self.call("Read", p, self.read("40 lines"))
        self.finish()
        printed = self.printed()
        for p in ("a.py", "b.py", "c.py"):
            self.assertIn(p, printed)

    def test_a_different_tool_starts_its_own_block(self):
        self.call("Read", "a.py", self.read("40 lines"))
        self.call("Search", "fog", self.read("3 in 2 files"))
        printed = self.printed()
        self.assertIn("Read", printed)
        self.assertIn("Search", printed)

    def test_a_failure_still_cannot_be_scrolled_past(self):
        self.call("Read", "a.py", self.read("40 lines"))
        self.call("Read", "b.py", None, ok=False)
        self.call("Read", "c.py", self.read("40 lines"))
        self.finish()
        printed = self.printed()
        self.assertIn("✗", printed, "the failure is not marked")
        self.assertIn("b.py", printed, "the failing call lost its subject")

    def test_a_write_breaks_the_batch(self):
        self.call(
            "Write",
            "a.py",
            {
                "kind": "count",
                "summary": "3 lines new",
                "short": "3 lines",
                "items": [],
            },
        )
        self.call(
            "Write",
            "b.py",
            {
                "kind": "count",
                "summary": "4 lines new",
                "short": "4 lines",
                "items": [],
            },
        )
        heads = [ln for ln in self.printed().splitlines() if "Write" in ln]
        self.assertEqual(
            len(heads), 2, "two writes to disk shared one head line"
        )

    def test_prose_ends_a_batch(self):
        self.call("Read", "a.py", self.read("40 lines"))
        render.end_batch()
        self.call("Read", "b.py", self.read("40 lines"))
        heads = [ln for ln in self.printed().splitlines() if "Read" in ln]
        self.assertEqual(len(heads), 2)

    def test_the_head_never_runs_past_the_edge(self):
        import re

        from rich.cells import cell_len

        for i in range(9):
            self.call(
                "Read",
                f"some/quite/long/path/number_{i}.py",
                self.read("40 lines"),
            )
        for ln in self.printed().splitlines():
            visible = re.sub(r"\x1b\[[0-9;]*m", "", ln)
            self.assertLessEqual(cell_len(visible), 82)


if __name__ == "__main__":
    unittest.main()

    def test_a_lone_call_does_not_name_its_argument_twice(self):
        # The head says `⧫ Skill(brainstorming)`.
        self.call("Skill", "brainstorming", self.read("in effect"))
        self.assertEqual(self.printed().count("brainstorming"), 1)

    def test_a_real_batch_does_name_each_one(self):
        for p in ("a.py", "b.py", "c.py"):
            self.call("Read", p, self.read("40 lines"))
        printed = self.printed()
        for p in ("b.py", "c.py"):
            self.assertIn(p, printed)
