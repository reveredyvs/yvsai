"""Pictures, math, a diagram and a chart, read off a real screen."""

from __future__ import annotations

import re
import struct
import sys
import tempfile
import time
import unittest
import zlib
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tests"))

from pty_screen import HAVE_PYTE, Driver, FeedHandler  # noqa: E402

SHOT: dict[str, str] = {}

ANSWER = (
    "The sum is $\\sum_{i=1}^{n} i$, so with $\\alpha_i$ it is:\n\n"
    "$$\n\\sum_{i=1}^{n} i = \\frac{n(n+1)}{2}\n$$\n\n"
    "```mermaid\ngraph TD\n  A[claim a name] --> B[write the row]\n```\n\n"
    "```chart\ntitle: per call\nread: 12 ms\nwrite: 30 ms\n```\n\n"
    "Set $HOME first."
)


def gradient_png(w: int, h: int) -> bytes:
    def chunk(tag: bytes, body: bytes) -> bytes:
        return (
            struct.pack(">I", len(body))
            + tag
            + body
            + struct.pack(">I", zlib.crc32(tag + body) & 0xFFFFFFFF)
        )

    raw = bytearray()
    for y in range(h):
        raw.append(0)
        for x in range(w):
            raw += bytes((x * 255 // w, y * 255 // h, 160))
    ihdr = struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", ihdr)
        + chunk(b"IDAT", zlib.compress(bytes(raw)))
        + chunk(b"IEND", b"")
    )


def drawn(d, secs: float = 20.0) -> None:
    """Wait for every picture on screen to be drawn: the turn can end while the
    worker is still drawing, and until it has the block is its cap and one row
    saying so."""
    end = time.time() + secs
    while time.time() < end:
        d._pump(0.3)
        if "drawing…" not in "\n".join(d.screen.display):
            d._pump(0.3)
            return


class MediaHandler(FeedHandler):
    def rounds(self):
        return [
            ("Loading the tool.", "tool_search", {"names": ["present_file"]}),
            ("Here it is.", "present_file", {"path": SHOT["path"]}),
        ]

    def final(self) -> str:
        return ANSWER


@unittest.skipUnless(HAVE_PYTE, "pyte is not installed")
class OnARealScreen(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="yvsai-media-")
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name) / "gradient.png"
        path.write_bytes(gradient_png(48, 16))
        SHOT["path"] = str(path)

    def boot(self, cols: int, rows: int = 80):
        d = Driver(
            cols=cols,
            rows=rows,
            handler=MediaHandler,
            env={
                "COLORTERM": "truecolor",
                "TERM_PROGRAM": None,
                "YVSAI_PICTURE_CELLS": "quadrants",
            },
        )
        d.__enter__()
        self.addCleanup(d.__exit__, None, None, None)
        frames = d.run([("turn", b"do the task\r", 60.0, b"Turn")])
        drawn(d)
        return d, d.snap()

    def test_everything_at_a_hundred_columns(self):
        d, grid = self.boot(100)
        text = "\n".join(grid)

        # The picture: its cap, and eight rows of cells in colour.
        self.assertIn("picture · gradient.png 48×16", text)
        rows = [i for i, r in enumerate(grid) if "▀▀▀▀" in r]
        self.assertEqual(len(rows), 8, text)
        # Column 20 of the first row is pixels (20, 0) over (20, 1) of
        # the gradient
        cell = d.screen.buffer[rows[0]][grid[rows[0]].index("▀") + 20]
        self.assertEqual(cell.fg, bytes((20 * 255 // 48, 0, 160)).hex())
        self.assertEqual(
            cell.bg, bytes((20 * 255 // 48, 255 // 16, 160)).hex()
        )

        # Math, inline and stacked; a shell variable left alone.
        self.assertIn("αᵢ", text)
        self.assertIn("n(n+1)", text)
        self.assertIn("──────", text)
        self.assertIn("Σ", text)
        self.assertNotIn("\\frac", text)
        self.assertIn("Set $HOME first.", text)

        # The diagram and the chart, under their caps.
        self.assertIn("diagram", text)
        self.assertIn("│ claim a name │", text)
        self.assertIn("▼", text)
        self.assertIn("chart · per call", text)
        self.assertIn("█", text)
        self.assertIn("30 ms", text)

    def test_nothing_runs_past_sixty_columns(self):
        d, grid = self.boot(60)
        text = "\n".join(grid)
        self.assertIn("│ claim a name │", text)
        rows = [r for r in grid if "▀▀▀▀" in r]
        self.assertTrue(rows, text)
        # A row that wrapped would leave a stub of cells on the row
        # below; every picture row is the same length.
        self.assertEqual(len({len(r.rstrip()) for r in rows}), 1, rows)
        # A drawing that wrapped would leave its bottom cap a different
        # width from its top, or a bar's number on the row below it.
        tops = [
            r
            for r in grid
            if "◤━ " in r and ("math" in r or "diagram" in r or "chart" in r)
        ]
        bottoms = [r.strip() for r in grid if re.fullmatch(r"◣━+◢", r.strip())]
        self.assertEqual(len(tops), 3, tops)
        self.assertEqual(
            sorted(len(t.strip()) for t in tops),
            sorted(len(b) for b in bottoms[-3:]),
            (tops, bottoms),
        )
        write = next(r for r in grid if "write" in r and "█" in r)
        self.assertIn("30 ms", write)

    def test_a_small_terminal_still_ends_the_turn_on_screen(self):
        # 80×24: the turn is longer than the screen, and its footer and
        # the composer are still where they belong under it.
        d, grid = self.boot(80, 24)
        self.assertTrue(any("⧫ Turn" in r for r in grid), grid)
        self.assertTrue(any("❯" in r for r in grid), grid)
        for r in grid:
            self.assertLessEqual(len(r), 80)


FIXTURES = Path(__file__).resolve().parent / "fixtures" / "pictures"

# Every glyph a sextant picture may draw: the sextants, and the four patterns
# Unicode gives to older blocks.
SEXTANT = set(" ▌▐█" + "".join(chr(c) for c in range(0x1FB00, 0x1FB3C)))


class OnePictureHandler(FeedHandler):
    def rounds(self):
        return [
            ("Loading the tool.", "tool_search", {"names": ["present_file"]}),
            ("Here it is.", "present_file", {"path": SHOT["path"]}),
        ]

    def final(self) -> str:
        return "Drawn above."


@unittest.skipUnless(HAVE_PYTE, "pyte is not installed")
class AChartAndAPhoto(unittest.TestCase):
    def boot(self, name: str, rows: int = 50):
        tmp = tempfile.TemporaryDirectory(prefix="yvsai-media-")
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name) / name
        path.write_bytes((FIXTURES / name).read_bytes())
        SHOT["path"] = str(path)
        d = Driver(
            cols=120,
            rows=rows,
            handler=OnePictureHandler,
            env={
                "COLORTERM": "truecolor",
                "TERM_PROGRAM": "vscode",
                "YVSAI_PICTURE_CELLS": None,
            },
        )
        d.__enter__()
        self.addCleanup(d.__exit__, None, None, None)
        d.run([("turn", b"do the task\r", 60.0, b"Turn")])
        drawn(d)
        return d

    def picture(self, d, name: str) -> list[list]:
        """The picture's cells, row by row: the rows under its cap, read
        against the ground the skin paints under everything, so a cell is the
        picture's when its background is not the ground's."""
        grid = d.snap()
        top = next(i for i, r in enumerate(grid) if f"picture · {name}" in r)
        ground = d.screen.buffer[top][0].bg
        # Under the cap and no further: the side column beside the
        # transcript paints a background of its own.
        right = grid[top].index("◥")
        out = []
        for row in range(top + 1, len(grid)):
            line = d.screen.buffer[row]
            cells = [line[c] for c in range(2, right + 1)]
            # A last row the picture fills two thirds of draws its
            # glyphs over the ground, so a glyph counts as well as
            # a colour.
            marked = [
                k
                for k, c in enumerate(cells)
                if c.bg != ground or c.data.strip()
            ]
            if not marked or any(c.data.isalnum() for c in cells):
                break
            out.append(cells[: marked[-1] + 1])
        return out

    def read(self, d, name: str, cols: int) -> list[list]:
        if cols != d.cols:
            d.resize(cols)
            d._pump(1.0)
            drawn(d)
        rows = self.picture(d, name)
        self.assertTrue(rows, d.snap())
        self.assertLessEqual(len(rows), 24)
        self.assertEqual(
            len({len(r) for r in rows}), 1, [len(r) for r in rows]
        )
        for r in rows:
            self.assertLessEqual(len(r) + 2, cols)
            for cell in r:
                self.assertIn(cell.data, SEXTANT, f"U+{ord(cell.data):04X}")
        for line in d.snap():
            self.assertLessEqual(len(line), cols)
        return rows

    def test_the_chart_is_sharp(self):
        d = self.boot("chart.png")

        def near_blue(rows) -> int:
            n = 0
            for r in rows:
                for cell in r:
                    for side in (cell.fg, cell.bg):
                        if len(side) != 6:
                            continue
                        c = bytes.fromhex(side)
                        n += (
                            sum(
                                abs(a - b)
                                for a, b in zip(c, (31, 119, 180), strict=True)
                            )
                            < 40
                        )
            return n

        wide = self.read(d, "chart.png", 120)
        self.assertEqual((len(wide), len(wide[0])), (24, 72))
        self.assertGreater(near_blue(wide), 20)
        # Its strokes drawn as strokes: cells split between two
        # colours.
        split = sum(c.data not in " █" for r in wide for c in r)
        self.assertGreater(split, 200)
        # At 80 the side column is a strip of six cells and the
        # transcript is that much narrower. At 60 there is no strip: 54
        # cells.
        mid = self.read(d, "chart.png", 80)
        self.assertEqual((len(mid), len(mid[0])), (23, 68))
        narrow = self.read(d, "chart.png", 60)
        self.assertEqual((len(narrow), len(narrow[0])), (18, 54))
        self.assertGreater(near_blue(narrow), 10)

    def test_a_short_window_gives_it_fewer_rows(self):
        # 24 rows of terminal leave 16 to a picture: the composer, its
        # status line, the cap and a few rows of the conversation stay.
        d = self.boot("chart.png", rows=24)
        # Read after the window is made taller, where the cap is in
        # view: a height alone redraws nothing, so the rows are those
        # drawn for 24.
        d.resize(120, 50)
        d._pump(1.0)
        rows = self.read(d, "chart.png", 120)
        self.assertEqual(len(rows), 16)
        self.assertEqual(len(rows[0]), 48)

    def test_the_photo_is_smooth(self):
        d = self.boot("photo.png")
        for cols in (120, 80):
            rows = self.read(d, "photo.png", cols)
            self.assertEqual((len(rows), len(rows[0])), (24, 48))
            colours = {side for r in rows for c in r for side in (c.fg, c.bg)}
            self.assertGreater(len(colours), 400)


if __name__ == "__main__":
    unittest.main()
