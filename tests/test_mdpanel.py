"""A document laid out for the panel, rather than dumped into it."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.ui.mdpanel import to_lines  # noqa: E402

DOC = """# Title

Some **prose** that is long enough to need folding at any sensible width,
because a paragraph is the thing a panel is worst at.

## Section

- a bullet whose text runs on well past the width and therefore has to
  wrap somewhere sensible
- short one

1. numbered, also long enough that it folds and has to line up under its
   own text rather than under the number
2. short

```python
def f(a, b, c, d, e, f, g, h, i, j, k, l, m, n, o, p, q, r, s, t, u, v):
    return a
```
"""


class ItNeverExceedsTheWidth(unittest.TestCase):
    """Anything drawn into a fixed window crops, never wraps."""

    def test_at_every_width(self):
        for w in (120, 100, 80, 60, 44, 30, 20):
            for ln in to_lines(DOC, w):
                with self.subTest(width=w, line=ln):
                    self.assertLessEqual(len(ln), w)


class StructureSurvives(unittest.TestCase):
    def lines(self, w=60):
        return to_lines(DOC, w)

    def test_a_heading_is_underlined_rather_than_styled(self):
        # The panel styles what it is handed, and ANSI inside a
        # prompt_toolkit fragment prints as escape codes rather than
        # colour.
        got = self.lines()
        self.assertEqual(got[0], "Title")
        self.assertTrue(set(got[1]) == {"═"}, got[1])

    def test_the_underline_matches_the_house_voice(self):
        # HARNESS asks the model to write headings underlined `═`.
        self.assertIn("═", "".join(self.lines()))

    def test_a_bullet_keeps_its_marker(self):
        self.assertTrue(
            any(ln.startswith("- a bullet") for ln in self.lines())
        )

    def test_a_bullet_wraps_under_its_text_not_its_marker(self):
        got = self.lines()
        i = next(i for i, ln in enumerate(got) if ln.startswith("- a bullet"))
        cont = got[i + 1]
        self.assertTrue(cont.startswith("  "), repr(cont))
        self.assertFalse(cont.startswith("- "), repr(cont))

    def test_a_numbered_item_lines_up_under_its_own_text(self):
        got = self.lines()
        i = next(i for i, ln in enumerate(got) if ln.startswith("1. numbered"))
        self.assertTrue(got[i + 1].startswith("   "), repr(got[i + 1]))

    def test_code_is_cropped_and_never_folded(self):
        # A wrapped line of code is a lie about the code, and the panel
        # scrolls sideways for nobody.
        got = to_lines(DOC, 40)
        body = [ln for ln in got if "def f(" in ln]
        self.assertEqual(len(body), 1)
        self.assertNotIn("return a", body[0])

    def test_the_fences_themselves_are_dropped(self):
        self.assertNotIn("```", "".join(self.lines()))

    def test_inline_emphasis_loses_its_asterisks(self):
        joined = " ".join(self.lines())
        self.assertIn("prose", joined)
        self.assertNotIn("**", joined)


class ItIsTidyAboutWhitespace(unittest.TestCase):
    def test_no_two_blank_lines_in_a_row(self):
        # A document written by a model has whatever spacing the model
        # felt like, and a panel sixteen rows tall cannot afford
        # someone's mood.
        got = to_lines("a\n\n\n\n\nb")
        self.assertNotIn(["", ""], [got[i : i + 2] for i in range(len(got))])

    def test_it_does_not_end_on_a_blank(self):
        self.assertNotEqual(to_lines("# x\n\n\n")[-1], "")

    def test_empty_in_empty_out(self):
        self.assertEqual(to_lines(""), [])
        self.assertEqual(to_lines(None), [])

    def test_a_silly_width_does_not_divide_by_zero(self):
        self.assertTrue(to_lines(DOC, 1))


class ItFoldsAtTheTerminalWidth(unittest.TestCase):
    def _artifact(self, cols: int) -> int:
        """Draw an artifact at `cols` and return the width it folded at."""
        from yvsai.app import Repl
        from yvsai.ui import mdpanel, render, theme

        app = object.__new__(Repl)
        app.screen = None
        app.theme = theme.get("default")  # `t` is a property over it
        seen = []

        def spy(body, width=None):
            seen.append(width)
            return ["x"]

        for mod, name, val in (
            (mdpanel, "to_lines", spy),
            (render, "width", lambda: cols),
        ):
            was = getattr(mod, name)
            setattr(mod, name, val)
            self.addCleanup(setattr, mod, name, was)
        app._show_artifact("plan", DOC, "a summary")
        self.assertEqual(len(seen), 1, "the document is folded exactly once")
        return seen[0]

    def test_a_wide_terminal_folds_wide(self):
        self.assertEqual(self._artifact(200), 192)

    def test_a_narrow_one_folds_narrow(self):
        self.assertEqual(self._artifact(84), 76)

    def test_a_terminal_too_narrow_to_subtract_from_has_a_floor(self):
        # The panel has to draw SOMETHING; folding at 2 columns is not
        # it.
        self.assertEqual(self._artifact(20), 30)


if __name__ == "__main__":
    unittest.main()
