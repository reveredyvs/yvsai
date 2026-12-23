"""The slots later surfaces fill, so none of them rewrites the root layout."""

from __future__ import annotations

import asyncio
import io
import tempfile
import unittest
from pathlib import Path

from prompt_toolkit.application.current import create_app_session, set_app
from prompt_toolkit.data_structures import Size
from prompt_toolkit.layout import Float, Window
from prompt_toolkit.layout.controls import FormattedTextControl
from prompt_toolkit.layout.dimension import Dimension as D
from prompt_toolkit.layout.mouse_handlers import MouseHandlers
from prompt_toolkit.layout.screen import Screen as PScreen
from prompt_toolkit.layout.screen import WritePosition
from prompt_toolkit.output.vt100 import Vt100_Output

from yvsai.ui import theme

from yvsai.ui.screen import Screen, Transcript

COLS, ROWS = 100, 30


def grid(sc) -> list[str]:
    """The screen's rows as characters, drawn the way the renderer draws them:
    the root container, then its floats."""
    ps, mh = PScreen(), MouseHandlers()

    async def draw():
        with set_app(sc.app):
            sc.app.layout.container.write_to_screen(
                ps, mh, WritePosition(0, 0, COLS, ROWS), "", False, None
            )
            ps.draw_all_floats()

    asyncio.run(draw())
    return [
        "".join(ps.data_buffer[y][x].char for x in range(COLS)).rstrip()
        for y in range(ROWS)
    ]


def text(word: str, rows: int = 1, cols: int | None = None) -> Window:
    return Window(
        FormattedTextControl(lambda: [("", word)]),
        height=D.exact(rows),
        width=D.exact(cols) if cols else None,
    )


class _Slots(unittest.TestCase):
    def setUp(self):
        out = io.StringIO()
        vt = Vt100_Output(
            out, lambda: Size(rows=ROWS, columns=COLS), term="xterm"
        )
        ctx = create_app_session(output=vt)
        ctx.__enter__()
        self.addCleanup(ctx.__exit__, None, None, None)
        self.tr = Transcript()
        self.sc = Screen(
            theme.get("fool", "night"),
            str(Path(tempfile.mkdtemp()) / "h"),
            self.tr,
        )
        self.tr.write("the transcript\n")

    def row_of(self, rows, needle):
        for i, r in enumerate(rows):
            if needle in r:
                return i
        self.fail(f"{needle!r} is not on screen:\n" + "\n".join(rows))

    def opening_rule(self, rows) -> int:
        return next(i for i, r in enumerate(rows) if r.startswith("◤"))


class EmptySlotsTakeNothing(_Slots):
    def test_the_screen_is_what_it_was(self):
        rows = grid(self.sc)
        self.assertEqual(self.row_of(rows, "the transcript"), 0)
        self.assertTrue(rows[-1])  # the status line is still the last row
        self.assertEqual(set(self.sc.slots), {"side", "under", "bar", "over"})
        self.assertEqual(self.sc.floats, [])


class EachSlotIsWhereItSays(_Slots):
    def test_side_is_right_of_the_transcript(self):
        self.sc.slots["side"].append(text("SIDECOL", rows=3, cols=12))
        rows = grid(self.sc)
        r = self.row_of(rows, "SIDECOL")
        self.assertGreater(rows[r].index("SIDECOL"), COLS - 13)
        self.assertEqual(self.row_of(rows, "the transcript"), 0)

    def test_under_sits_between_the_transcript_and_the_composer(self):
        self.sc.slots["under"].append(text("UNDERPANE", rows=2))
        rows = grid(self.sc)
        self.assertLess(
            self.row_of(rows, "UNDERPANE"), self.opening_rule(rows)
        )
        self.assertGreater(self.row_of(rows, "UNDERPANE"), 0)

    def test_bar_is_the_row_above_the_opening_rule(self):
        self.sc.slots["bar"].append(text("FINDBAR"))
        rows = grid(self.sc)
        self.assertEqual(
            self.row_of(rows, "FINDBAR") + 1, self.opening_rule(rows)
        )

    def test_over_stands_in_for_the_transcript_and_goes_again(self):
        board = text("THEBOARD", rows=5)
        self.sc.slots["over"].append(board)
        rows = grid(self.sc)
        self.row_of(rows, "THEBOARD")
        self.assertFalse(any("the transcript" in r for r in rows))
        self.sc.slots["over"].remove(board)
        self.assertEqual(self.row_of(grid(self.sc), "the transcript"), 0)

    def test_a_float_is_drawn_over_everything(self):
        self.sc.floats.append(
            Float(content=text("TOAST", cols=5), top=0, right=0)
        )
        rows = grid(self.sc)
        self.assertTrue(rows[0].endswith("TOAST"))
        self.assertIn("the transcript", rows[0])


if __name__ == "__main__":
    unittest.main()
