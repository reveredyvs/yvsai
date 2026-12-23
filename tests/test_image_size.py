"""An image goes out at a size the provider will take."""

from __future__ import annotations

import base64
import struct
import sys
import unittest
import zlib
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.core import imaging  # noqa: E402


def png(w: int, h: int) -> bytes:
    """A real PNG of the given size, so the header parse is not a fake."""

    def chunk(tag, data):
        c = tag + data
        return (
            struct.pack(">I", len(data)) + c + struct.pack(">I", zlib.crc32(c))
        )

    raw = b"".join(b"\x00" + b"\x00\x00\x00" * w for _ in range(h))
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(raw))
        + chunk(b"IEND", b"")
    )


def jpeg(w: int, h: int) -> bytes:
    """Enough of a JPEG for the SOF0 frame header to be readable."""
    return (
        b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00"
        + b"\xff\xc0\x00\x11\x08"
        + struct.pack(">HH", h, w)
        + b"\x03\x01\x22\x00\x02\x11\x01\x03\x11\x01"
        + b"\xff\xd9"
    )


class ReadingTheSize(unittest.TestCase):
    def test_a_png(self):
        self.assertEqual(imaging.dimensions(png(2400, 900)), (2400, 900))

    def test_a_jpeg(self):
        self.assertEqual(imaging.dimensions(jpeg(1024, 768)), (1024, 768))

    def test_a_gif(self):
        data = b"GIF89a" + struct.pack("<HH", 320, 240) + b"\x00" * 8
        self.assertEqual(imaging.dimensions(data), (320, 240))

    def test_something_that_is_not_an_image(self):
        self.assertIsNone(imaging.dimensions(b"hello world, not a picture"))

    def test_a_truncated_header_is_not_guessed_at(self):
        self.assertIsNone(imaging.dimensions(png(100, 100)[:12]))


class DecidingWhetherItFits(unittest.TestCase):
    def test_under_the_cap_is_left_exactly_alone(self):
        data = png(800, 600)
        self.assertIs(imaging.fit(data, max_edge=2000), data)

    def test_over_the_cap_on_either_edge_is_too_big(self):
        self.assertTrue(imaging.too_big(png(2400, 100), 2000))
        self.assertTrue(imaging.too_big(png(100, 2400), 2000))
        self.assertFalse(imaging.too_big(png(2000, 2000), 2000))

    def test_a_file_that_is_not_an_image_is_left_alone(self):
        data = b"not a picture"
        self.assertIs(imaging.fit(data, max_edge=100), data)

    def test_with_no_tool_to_shrink_with_it_gives_up_rather_than_lies(self):
        # None means "could not", and the caller drops the part with a
        # note. Returning the original would send the 400 again.
        big = png(2400, 900)
        self.assertIsNone(imaging.fit(big, max_edge=2000, tools=()))


class TheDefaultCap(unittest.TestCase):
    def test_it_is_under_the_many_image_limit(self):
        # The provider refused at 2000 for a many-image request; the
        # cap has to be below that, not equal to it.
        self.assertLessEqual(imaging.MAX_EDGE, 2000)


class RepairingAHistoryThatAlreadyCarriesOne(unittest.TestCase):
    """The half that unsticks a session rather than preventing one."""

    def part(self, data: bytes) -> dict:
        b64 = base64.b64encode(data).decode()
        return {
            "type": "image_url",
            "image_url": {"url": f"data:image/png;base64,{b64}"},
        }

    def test_an_oversized_part_is_replaced_by_a_note(self):
        # With nothing available to shrink with, the part must still
        # leave: the request has to become one the provider will take.
        parts = [{"type": "text", "text": "look"}, self.part(png(2400, 900))]
        out, n = imaging.fit_media(parts, max_edge=2000, tools=())
        self.assertEqual(n, 1)
        self.assertEqual(len(out), 2)
        self.assertTrue(all(p["type"] == "text" for p in out))
        self.assertIn("2400", out[1]["text"])

    def test_a_part_that_fits_is_untouched(self):
        parts = [self.part(png(800, 600))]
        out, n = imaging.fit_media(parts, max_edge=2000, tools=())
        self.assertEqual(n, 0)
        self.assertEqual(out, parts)

    def test_plain_text_content_is_returned_as_it_came(self):
        self.assertEqual(imaging.fit_media("hello", 2000), ("hello", 0))


if __name__ == "__main__":
    unittest.main()
