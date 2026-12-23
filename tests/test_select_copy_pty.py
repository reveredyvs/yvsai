"""Select, copy, paste and click, on the real binary with real mouse bytes."""

from __future__ import annotations

import base64
import re
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from tests.pty_screen import HAVE_PYTE, Driver, FeedHandler  # noqa: E402

PARA = (
    "The gold price moved twice today, once at the open and once after "
    "the central bank spoke, and the second move undid most of the first "
    "one by the close of trading in London, which is where the figure "
    "for the day is fixed and where most of the volume went through."
)
URL = "https://example.com/reports/" + "quarter/" * 12 + "gold.html"
SHOT: dict[str, str] = {}
DESK = {"DISPLAY": ":919", "XDG_SESSION_TYPE": "x11"}


class CopyHandler(FeedHandler):
    def final(self) -> str:
        return f"{PARA}\n\nThe chart is at {URL} and the notes are in {SHOT['path']} today.\n"


def sgr(button: int, x: int, y: int, down: bool = True) -> bytes:
    return f"\x1b[<{button};{x + 1};{y + 1}{'M' if down else 'm'}".encode()


def drag(a: tuple[int, int], b: tuple[int, int]) -> bytes:
    """Press at `a`, move with the button held to `b` a row at a time, and
    release there: (row, column) each, 0-based off the grid."""
    (y0, x0), (y1, x1) = a, b
    out = sgr(0, x0, y0)
    step = 1 if y1 >= y0 else -1
    for y in range(y0, y1 + step, step):
        out += sgr(32, x1 if y == y1 else 2, y)
    return out + sgr(0, x1, y1, down=False)


def click(y: int, x: int) -> bytes:
    return sgr(0, x, y) + sgr(0, x, y, down=False)


def row_with(frame: list[str], needle: str) -> int:
    for i, row in enumerate(frame):
        if needle in row:
            return i
    raise AssertionError(f"{needle!r} on no row:\n" + "\n".join(frame))


def osc52(raw: bytes) -> list[str]:
    return [
        base64.b64decode(m).decode()
        for m in re.findall(rb"\x1b\]52;c;([A-Za-z0-9+/=]*)\x1b\\", raw)
    ]


@unittest.skipUnless(HAVE_PYTE, "pyte is not installed")
class _Boot(unittest.TestCase):
    cols = 80

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="yvsai-copy-")
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name) / "notes.md"
        path.write_text("notes\n")
        SHOT["path"] = str(path)
        self.path = str(path)

    def boot(self):
        d = Driver(cols=self.cols, rows=44, handler=CopyHandler, env=DESK)
        d.__enter__()
        self.addCleanup(d.__exit__, None, None, None)
        self.d = d
        frames = d.run([("turn", b"do the task\r", 60.0, b"Turn")])
        return frames["turn"]

    def reversed_text(self, y: int) -> str:
        return "".join(
            c.data for c in self.d.screen.buffer[y].values() if c.reverse
        )


class AtEighty(_Boot):
    cols = 80

    def test_a_drag_over_the_band_copies_it_clean(self):
        frame = self.boot()
        top = row_with(frame, "Bash")
        last = row_with(frame, "volume went through.")
        end = frame[last].index("through.") + len("through.") - 1
        # The premise: the paragraph is broken at this width.
        self.assertNotIn("London", frame[row_with(frame, "The gold price")])

        frames = self.d.run([("drag", drag((top, 0), (last, end)), 2.0)])
        copied = self.d.copied()
        self.assertEqual(len(copied), 1, frames["drag"])
        text = copied[0]
        for mark in ("┆", "⧫", "⋯", "◍", "▎"):
            self.assertNotIn(mark, text)
        lines = text.split("\n")
        self.assertTrue(lines[0].startswith("Bash"), lines)
        self.assertIn(PARA, lines)
        self.assertIn(text, osc52(bytes(self.d.raw)))
        self.assertIn(
            "The gold",
            self.reversed_text(row_with(frames["drag"], "The gold")),
        )
        self.assertTrue(
            any(re.search(r"copied \d+ lines", r) for r in frames["drag"])
            and any("characters" in r for r in frames["drag"]),
            "\n".join(frames["drag"]),
        )

        # ^C with the selection up copies it again, clears it, and the
        # program is still here.
        frames = self.d.run([("copy", b"\x03", 1.5)])
        self.assertEqual(len(self.d.copied()), 2)
        self.assertEqual(self.d.copied()[1], text)
        y = row_with(frames["copy"], "The gold")
        self.assertEqual(self.reversed_text(y), "")
        frames = self.d.run(
            [("type", b"half a thought", 1.0), ("clear", b"\x03", 1.0)]
        )
        self.assertTrue(any("half a thought" in r for r in frames["type"]))
        self.assertFalse(any("half a thought" in r for r in frames["clear"]))
        self.assertEqual(len(self.d.copied()), 2)

    def test_a_drag_begun_on_a_blank_row_starts_there(self):
        frame = self.boot()
        blank = row_with(frame, "The gold price") - 1
        self.assertEqual(frame[blank].strip(" ┆"), "", frame[blank])
        last = row_with(frame, "volume went through.")
        end = frame[last].index("through.") + len("through.") - 1
        self.d.run([("drag", drag((blank, 10), (last, end)), 2.0)])
        self.assertEqual(self.d.copied(), [PARA])

    def test_a_release_over_the_composer_ends_on_the_transcript(self):
        frame = self.boot()
        y = row_with(frame, "The gold price")
        x = frame[y].index("The gold")
        composer = row_with(frame, "❯")
        frames = self.d.run([("drag", drag((y, x), (composer, 6)), 2.0)])
        copied = self.d.copied()
        self.assertEqual(len(copied), 1, "\n".join(frames["drag"]))
        self.assertTrue(copied[0].startswith(PARA), copied)
        self.assertIn("2 calls", copied[0])
        self.assertNotIn("❯", copied[0])

    def test_ctrl_v_pastes_the_desktop_s_text(self):
        self.boot()
        self.d.set_clipboard("pasted from the desktop")
        frames = self.d.run([("paste", b"\x16", 2.0)])
        self.assertTrue(
            any("pasted from the desktop" in r for r in frames["paste"]),
            "\n".join(frames["paste"]),
        )

    def test_a_plain_click_opens_a_link_and_a_path(self):
        frame = self.boot()
        # The address is broken across rows; its last piece is clicked.
        y = row_with(frame, "gold.html")
        x = frame[y].index("gold.html") + 2
        frames = self.d.run([("url", click(y, x), 2.0)])
        self.assertEqual(self.d.opened(), [URL])
        self.assertTrue(
            any(
                "opening" in a and "https://example.com" in b
                for a, b in zip(frames["url"], frames["url"][1:], strict=False)
            ),
            "\n".join(frames["url"]),
        )
        y = row_with(frame, "notes.md")
        x = frame[y].index("notes.md") + 1
        self.d.run([("path", click(y, x), 2.0)])
        self.assertEqual(self.d.opened(), [URL, self.path])

    def test_a_drag_over_an_address_opens_nothing(self):
        frame = self.boot()
        y = row_with(frame, "gold.html")
        x = frame[y].index("gold.html")
        start = row_with(frame, "The chart is at")
        x0 = frame[start].index("The chart")
        self.d.run([("drag", drag((start, x0), (y, x + 3)), 2.0)])
        self.assertEqual(self.d.opened(), [])
        self.assertEqual(len(self.d.copied()), 1)
        self.assertIn(
            "The chart is at https://example.com", self.d.copied()[0]
        )


SHORT = "https://example.com/x"


class ShortRowsHandler(FeedHandler):
    """An answer of short rows: an address alone on one, a path alone on
    another, and the rest of each row empty."""

    def final(self) -> str:
        return f"Look here:\n\n{SHORT}\n\nThe notes:\n\n{SHOT['path']}\n"


class WhereAClickLands(_Boot):
    """Only a press and a release of the left button on the cells an address or
    a path is drawn in opens it."""

    def boot(self):
        d = Driver(cols=80, rows=44, handler=ShortRowsHandler, env=DESK)
        d.__enter__()
        self.addCleanup(d.__exit__, None, None, None)
        self.d = d
        frames = d.run([("turn", b"do the task\r", 60.0, b"Turn")])
        return frames["turn"]

    def test_the_empty_cells_right_of_a_row_open_nothing(self):
        # prompt_toolkit maps a click right of a row's text onto the
        # row's last character, which here is the address's or the
        # path's
        f = self.boot()
        y = row_with(f, "example.com/x")
        self.d.run([("url", click(y, 70), 1.5)])
        y = row_with(f, "notes.md")
        self.d.run([("path", click(y, 60), 1.5)])
        self.assertEqual(self.d.opened(), [])
        # The control: on the cells themselves both open.
        x = f[row_with(f, "example.com/x")].index("example.com")
        self.d.run([("on", click(row_with(f, "example.com/x"), x), 1.5)])
        x = f[y].index("notes.md")
        self.d.run([("on2", click(y, x), 1.5)])
        self.assertEqual(self.d.opened(), [SHORT, self.path])

    def test_a_right_or_middle_click_opens_nothing(self):
        f = self.boot()
        y = row_with(f, "example.com/x")
        x = f[y].index("example.com")
        self.d.run(
            [
                ("right", sgr(2, x, y) + sgr(2, x, y, down=False), 1.5),
                ("middle", sgr(1, x, y) + sgr(1, x, y, down=False), 1.5),
            ]
        )
        self.assertEqual(self.d.opened(), [])

    def test_a_right_click_after_a_drag_copies_nothing_again(self):
        f = self.boot()
        a = row_with(f, "Look here")
        b = row_with(f, "The notes")
        self.d.run([("drag", drag((a, 2), (b, 8)), 2.0)])
        self.assertEqual(len(self.d.copied()), 1)
        y = row_with(f, "example.com/x")
        x = f[y].index("example.com")
        self.d.run([("right", sgr(2, x, y) + sgr(2, x, y, down=False), 1.5)])
        self.assertEqual(len(self.d.copied()), 1)
        self.assertEqual(self.d.opened(), [])

    def test_a_drag_begun_on_the_composer_opens_nothing(self):
        f = self.boot()
        y = row_with(f, "example.com/x")
        x = f[y].index("example.com")
        comp = row_with(f, "\u276f")
        seq = sgr(0, 6, comp) + sgr(32, x, y) + sgr(0, x, y, down=False)
        self.d.run([("drag", seq, 1.5)])
        self.assertEqual(self.d.opened(), [])
        self.assertEqual(self.d.copied(), [])

    def test_a_click_that_slips_one_cell_still_opens(self):
        f = self.boot()
        y = row_with(f, "example.com/x")
        x = f[y].index("example.com")
        seq = sgr(0, x, y) + sgr(32, x + 1, y) + sgr(0, x + 1, y, down=False)
        self.d.run([("slip", seq, 1.5)])
        self.assertEqual(self.d.opened(), [SHORT])
        self.assertEqual(self.d.copied(), [])


class AtOneTwenty(_Boot):
    cols = 120

    def test_the_paragraph_comes_back_whole(self):
        frame = self.boot()
        first = row_with(frame, "The gold price")
        last = row_with(frame, "volume went through.")
        self.assertGreater(last, first, "the paragraph does not wrap here")
        x0 = frame[first].index("The gold")
        end = frame[last].index("through.") + len("through.") - 1
        self.d.run([("drag", drag((first, x0), (last, end)), 2.0)])
        self.assertEqual(self.d.copied(), [PARA])


if __name__ == "__main__":
    unittest.main()
