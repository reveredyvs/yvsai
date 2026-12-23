"""Nothing opens itself."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.ui.screen import Transcript  # noqa: E402


class FoldingIsSymmetric(unittest.TestCase):
    """The click requirement, asserted rather than assumed."""

    def setUp(self):
        self.tr = Transcript()

    def add(self, kind="output"):
        self.tr.write("head\n")
        start = self.tr.mark()
        self.tr.write("body one\nbody two\n")
        return self.tr.fold_from(start, kind, "  summary")

    def test_a_second_toggle_closes_what_the_first_opened(self):
        b = self.add()
        self.assertTrue(b.collapsed)
        self.tr.toggle(b)
        self.assertFalse(b.collapsed)
        self.tr.toggle(b)
        self.assertTrue(b.collapsed)

    def test_it_works_the_same_for_every_kind(self):
        for kind in ("output", "reasoning", "result"):
            with self.subTest(kind=kind):
                b = self.add(kind)
                self.tr.toggle(b)
                self.assertFalse(b.collapsed)
                self.tr.toggle(b)
                self.assertTrue(b.collapsed)

    def test_an_expanded_block_stops_claiming_things_are_hidden(self):
        self.tr.write("head\n")
        start = self.tr.mark()
        self.tr.write("body\n")
        b = self.tr.fold_from(start, "output", "  … 7 more lines hidden ⋯")
        collapsed = b.header()
        self.assertIn("hidden", collapsed)
        self.tr.toggle(b)
        self.assertNotIn("hidden", b.header())
        self.assertIn("shown", b.header())


class TheHintAndTheKeymapAgree(unittest.TestCase):
    """A fold that names a key, and a keymap that names its meaning."""

    def test_every_key_a_fold_hint_names_is_in_the_keymap(self):
        import re

        from yvsai.ui import keymap, screen

        src = Path(screen.__file__).read_text()
        named = set(re.findall(r"ctrl[+-]([a-zA-Z])", src))
        declared = {b.key.lower().lstrip("^") for b in keymap.BINDINGS}
        for key in named:
            with self.subTest(key=key):
                self.assertIn(
                    key.lower(),
                    declared,
                    f"a fold hint offers ctrl+{key} and ? never mentions it",
                )

    def test_the_key_that_expands_output_is_described_as_doing_that(self):
        from yvsai.ui import keymap

        row = next(b for b in keymap.BINDINGS if b.key == "^O")
        self.assertIn("output", row.what)


class NothingOpensItself(unittest.TestCase):
    def setUp(self):
        self.tr = Transcript()

    def add(self):
        start = self.tr.mark()
        self.tr.write("body\n")
        b = self.tr.fold_from(start, "result", "  summary")
        self.tr.collapse_all("result")
        return b

    def test_the_first_result_is_folded(self):
        self.assertTrue(self.add().collapsed)

    def test_a_second_one_changes_nothing(self):
        first = self.add()
        second = self.add()
        self.assertTrue(first.collapsed)
        self.assertTrue(second.collapsed)

    def test_none_of_them_are_open(self):
        blocks = [self.add() for _ in range(4)]
        self.assertEqual([b.collapsed for b in blocks], [1, 1, 1, 1])

    def test_a_block_opened_by_hand_stays_open(self):
        first = self.add()
        self.tr.toggle(first)
        self.add()
        self.assertFalse(first.collapsed, "it was closed behind them")

    def test_it_leaves_other_kinds_alone(self):
        # Reasoning has its own key and its own rules; folding it here
        # would take a decision that belongs to ^R.
        start = self.tr.mark()
        self.tr.write("thinking\n")
        think = self.tr.fold_from(start, "reasoning", "  thought")
        self.tr.toggle(think)
        self.add()
        self.assertFalse(think.collapsed, "auto-collapse closed the thinking")

    def test_reopening_an_older_one_survives_the_next_result(self):
        # Undoing the automation must stick, or the automation is
        # fighting the user using it.
        first = self.add()
        self.add()
        self.tr.toggle(first)
        self.add()
        self.assertFalse(first.collapsed, "it was closed again behind them")


if __name__ == "__main__":
    unittest.main()
