"""A styled word longer than the line, drawn by the real binary."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tests"))

from pty_screen import HAVE_PYTE, Driver, FeedHandler  # noqa: E402

# Letters no other word of the answer holds, so a cell is the token's.
CODE = "z" * 130
BOLD = "Z" * 100
PATH = "j" * 110
WIDE = "漢" * 60
GONE = " ".join(["gone"] * 24)
ANSWER = (
    f"Run `{CODE}` first, then read **{BOLD}** twice.\n\n"
    f"- try `curl -H x https://ex.com/{PATH}` now\n\n"
    "See **bold** and [docs](https://ex.com/d) or `pip` and "
    "[more](https://ex.com/m) too.\n\n"
    f"Then ~~{GONE}~~ after.\n\n"
    f"Name `{WIDE}` ok."
)


class LongWords(FeedHandler):
    def rounds(self):
        return []

    def final(self) -> str:
        return ANSWER


def _cells(cells, glyph: str, rows: range):
    """Every cell of `rows` drawing `glyph`, as (row, column, cell)."""
    return [
        (y, x, c)
        for y in rows
        for x, c in enumerate(cells[y])
        if c.data == glyph
    ]


@unittest.skipUnless(HAVE_PYTE, "pyte is not installed")
class TheLongWords(unittest.TestCase):
    def check(self, cols: int) -> None:
        d = Driver(cols=cols, rows=50, handler=LongWords)
        # The spans' own bold is what this reads, so the screen's heavy
        # text (`text_weight`, every cell bold) is switched off for it.
        Path(d.home, "settings.json").write_text('{"text_weight": "regular"}')
        with d:
            d.run([("turn", b"do the task\r", 60.0, b"ok.")])
            # Read inside the boot: the driver resets its screen on
            # exit.
            cells = [
                [d.screen.buffer[y][x] for x in range(cols)]
                for y in range(d.screen.lines)
            ]
        grid = ["".join(c.data for c in row) for row in cells]
        shown = "\n".join(grid)
        run = next(y for y, r in enumerate(grid) if "▎ Run" in r)
        end = next(y for y, r in enumerate(grid) if y > run and " ok." in r)
        answer = range(run, end + 1)
        plain = cells[run][grid[run].index("Run")].fg

        def pieces(glyph, count, indent, styled, opens_at=None):
            found = _cells(cells, glyph, answer)
            self.assertEqual(len(found), count, shown)
            rows = sorted({y for y, _x, _c in found})
            self.assertGreater(len(rows), 1, shown)
            for y in rows:
                first = min(x for yy, x, _c in found if yy == y)
                at = opens_at if y == rows[0] and opens_at else indent
                self.assertEqual(first, at, f"row {y}:\n{shown}")
                for x in range(first):
                    self.assertFalse(cells[y][x].bold, f"row {y}")
            for y, x, cell in found:
                self.assertTrue(styled(cell), f"({y}, {x}) {cell}:\n{shown}")
            return rows

        accent = _cells(cells, "z", answer)[0][2].fg
        self.assertNotEqual(accent, plain)
        pieces("z", len(CODE), 2, lambda c: c.fg == accent)
        pieces("Z", len(BOLD), 2, lambda c: c.bold)
        pieces("漢", len(WIDE), 2, lambda c: c.fg == accent)
        # The address opens on the bullet's next row, under its text,
        # and keeps the colour `curl` opened on the row before it.
        rows = pieces(
            "j", len(PATH), 4, lambda c: c.fg == accent, opens_at=4 + 15
        )
        head = rows[0]
        self.assertTrue(grid[head].startswith("    https://ex.com/j"), shown)
        self.assertIn("• try curl -H x", grid[head - 1], shown)
        self.assertEqual(cells[head][4].fg, accent, shown)

        # A span before a link: no escape's parameters and no bracket
        # on screen, the bold word bold and both titles in the accent.
        for y in answer:
            for scrap in ("1m", "[docs", "[more", "]("):
                self.assertNotIn(scrap, grid[y], shown)

        def word(text):
            y = next(y for y in answer if f" {text} " in f"{grid[y]} ")
            x = f"{grid[y]} ".index(f" {text} ") + 1
            return cells[y][x : x + len(text)]

        self.assertTrue(all(c.bold for c in word("bold")), shown)
        for title in ("docs", "pip", "more"):
            self.assertTrue(all(c.fg == accent for c in word(title)), title)

        # A struck phrase that wraps is struck on every row it reaches
        # and nowhere else: not the indent under it, not the rest of a
        # row.
        struck = [y for y in answer if "gone" in grid[y]]
        self.assertGreater(len(struck), 1, shown)
        for y in struck:
            row = grid[y]
            first, last = row.index("gone"), row.rindex("gone") + 4
            for x, c in enumerate(cells[y]):
                inside = first <= x < last
                self.assertEqual(c.strikethrough, inside, f"({y}, {x})")

    def test_at_sixty_columns(self):
        self.check(60)

    def test_at_eighty_columns(self):
        self.check(80)


if __name__ == "__main__":
    unittest.main()
