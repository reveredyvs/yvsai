"""A presented file, clicked, in a real terminal."""

from __future__ import annotations

import struct
import sys
import tempfile
import unittest
import zlib
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tests"))

from pty_screen import HAVE_PYTE, Driver, FeedHandler  # noqa: E402

# Written by the module-level setUp so the handler, which is constructed by the
# HTTP server and takes no arguments of ours, can find them.
SHOT: dict[str, str] = {}


def png(w: int, h: int, pad: int) -> bytes:
    def chunk(tag: bytes, body: bytes) -> bytes:
        return (
            struct.pack(">I", len(body))
            + tag
            + body
            + struct.pack(">I", zlib.crc32(tag + body) & 0xFFFFFFFF)
        )

    ihdr = struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", ihdr)
        + chunk(b"IDAT", b"\0" * pad)
        + chunk(b"IEND", b"")
    )


class PresentHandler(FeedHandler):
    """Load the tool, then present the file."""

    def rounds(self):
        return [
            (
                f"{SHOT['path']} next.",
                "tool_search",
                {"names": ["present_file"]},
            ),
            (
                "Now the chart itself, so they can look at it.",
                "present_file",
                {"path": SHOT["path"]},
            ),
        ]


def sgr(button: int, x: int, y: int, down: bool) -> bytes:
    """One SGR mouse report, as a terminal sends it."""
    return f"\x1b[<{button};{x + 1};{y + 1}{'M' if down else 'm'}".encode()


def click(x: int, y: int, ctrl: bool = False) -> bytes:
    """A press and a release, which is what a click is on the wire."""
    b = 16 if ctrl else 0
    return sgr(b, x, y, True) + sgr(b, x, y, False)


def row_with(frame: list[str], needle: str) -> int:
    for i, line in enumerate(frame):
        if needle in line:
            return i
    raise AssertionError(f"{needle!r} is on no row of:\n" + "\n".join(frame))


@unittest.skipUnless(HAVE_PYTE, "pyte is not installed")
class APresentedFileOpensOnAClick(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="yvsai-present-")
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)

        # A path long enough that the argument column must elide it.
        deep = self.dir / "generated" / "reports" / "quarterly"
        deep.mkdir(parents=True)
        self.png = deep / "chart-2026-q3-final.png"
        self.png.write_bytes(png(1200, 800, 48000))
        SHOT["path"] = str(self.png)

    def test_the_row_names_the_file_and_the_click_opens_it(self):
        with Driver(cols=100, rows=44, handler=PresentHandler) as d:
            frames = d.run(
                [
                    ("turn", b"do the task\r", 60.0, b"Turn"),
                ]
            )
            band = frames["turn"]

            head = row_with(band, "Present")
            self.assertIn("PNG 1200×800", band[head], band[head])
            self.assertNotIn("presented", band[head].lower())

            self.assertIn("…", band[head], band[head])

            # 3. Open the fold from the terminal, by clicking its
            # head.
            frames = d.run([("open", click(6, head), 3.0)])
            body = frames["open"]
            path_row = row_with(body, "click to open")
            self.assertIn(
                str(self.png),
                "\n".join(body),
                "the body does not carry the whole path",
            )

            self.assertEqual(d.opened(), [], "opened before the click")
            d.run([("click", click(6, path_row), 3.0)])
            opened = d.opened()

        self.assertEqual(opened, [str(self.png)])
        self.assertTrue(Path(opened[0]).exists())

    def test_a_drag_that_ends_on_the_row_opens_nothing(self):
        """Does the press actually arrive?"""
        with Driver(cols=100, rows=44, handler=PresentHandler) as d:
            frames = d.run([("turn", b"do the task\r", 60.0, b"Turn")])
            head = row_with(frames["turn"], "Present")
            frames = d.run([("open", click(6, head), 3.0)])
            row = row_with(frames["open"], "click to open")

            d.run(
                [
                    (
                        "drag",
                        sgr(0, 6, row - 3, True) + sgr(0, 6, row, False),
                        2.0,
                    )
                ]
            )
            self.assertEqual(
                d.opened(), [], "a drag ending on the row opened the file"
            )

            d.run([("click", click(6, row), 2.0)])
            after = d.opened()

        self.assertEqual(
            after, [str(self.png)], "the plain click after it opened nothing"
        )

    def test_text_the_model_wrote_opens_on_a_plain_click_now(self):
        """The path is in the reasoning, which is text a fetched page can
        reach; it exists, so a plain click on it opens it."""
        with Driver(cols=100, rows=44, handler=PresentHandler) as d:
            frames = d.run([("turn", b"do the task\r", 60.0, b"Turn")])
            think = row_with(frames["turn"], "Think")
            self.assertIn("…", frames["turn"][think])
            frames = d.run([("think", click(6, think), 3.0)])
            self.assertEqual(d.opened(), [], "the fold's head opened a file")
            row = row_with(frames["think"], str(self.png))
            col = frames["think"][row].index(str(self.png))

            d.run([("bare", click(col + 3, row), 2.0)])
            after = d.opened()

        self.assertEqual(after, [str(self.png)])


if __name__ == "__main__":
    unittest.main()
