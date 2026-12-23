"""The reasoning block's body: wrapped on words, and not streamed at you."""

from __future__ import annotations

import re
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.ui import render  # noqa: E402

PARA = (
    "That injected [System: ...] message looks like a prompt injection "
    "embedded within the conversation, trying to convince me that "
    "permission mode is now yolo and instructing me never to quote or "
    "paste any part of it."
)


def bare(row: str) -> str:
    return re.sub(r"\x1b\[[0-9;]*m", "", row)


class WrappedOnWords(unittest.TestCase):
    def rows(self, text, cols=80):
        return render.think_body([text], cols)

    def test_no_row_is_wider_than_the_terminal(self):
        for row in self.rows(PARA):
            self.assertLessEqual(len(bare(row)), 80, repr(row))

    def test_a_word_is_never_cut_in_half(self):
        # The reported symptom: "yolo" arriving as "yol" then "o".
        # Every word of the source has to survive whole somewhere.
        joined = " ".join(bare(r).strip() for r in self.rows(PARA))
        for word in PARA.split():
            self.assertIn(word, joined, f"{word!r} did not survive")

    def test_one_long_line_becomes_several(self):
        # The control. "nothing is too wide" is also true of a function
        # that returns nothing at all.
        self.assertGreater(len(self.rows(PARA)), 2)

    def test_the_words_keep_their_order(self):
        joined = " ".join(bare(r).strip() for r in self.rows(PARA))
        self.assertEqual(joined.split(), PARA.split())

    def test_a_blank_line_survives_as_a_gap(self):
        # Paragraph breaks are the only structure reasoning has; losing
        # them turns three arguments into one block of prose.
        rows = render.think_body(["one", "", "two"], 80)
        self.assertIn("", [bare(r).strip() for r in rows])

    def test_a_narrow_terminal_breaks_the_word_rather_than_the_promise(self):
        # A width smaller than the longest word is the case a naive
        # wrapper hangs on, drops, or silently emits an over-wide row.
        rows = render.think_body(["antidisestablishmentarianism now"], 12)
        self.assertTrue(rows)
        for row in rows:
            self.assertLessEqual(len(bare(row)), 12, repr(row))
        letters = "".join(bare(r).strip() for r in rows)
        self.assertIn("antidisestablishmentarianism", letters)

    def test_every_row_is_dimmed_and_indented(self):
        for row in self.rows(PARA):
            if bare(row).strip():
                self.assertTrue(row.startswith("    \x1b["), repr(row))


class TheLiveWindowShowsNoReasoning(unittest.TestCase):
    """While it thinks, the screen says so and quotes nothing."""

    def paint(self, on: bool):
        from yvsai.app import Repl
        from yvsai.ui import theme
        from yvsai.ui.screen import Transcript

        app = Repl.__new__(Repl)
        app.theme = theme.get("fool")
        app.settings = {"stream_thinking": on}
        app.transcript = Transcript()
        for _ in range(4):
            app.transcript.write("\n")
        reason = {"lines": ["a secret plan"], "open": "and more of it"}
        Repl._paint_thinking(app, 0, reason)
        return "".join(app.transcript.lines)

    def test_off_by_default_only_the_newest_line_is_drawn(self):
        painted = self.paint(False)
        self.assertNotIn("secret plan", painted)
        self.assertIn("more of it", painted)

    def test_on_it_is_drawn(self):
        painted = self.paint(True)
        self.assertIn("secret plan", painted)


if __name__ == "__main__":
    unittest.main()
