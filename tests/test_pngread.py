"""A PNG read with the standard library, and bounded before it works."""

from __future__ import annotations

import struct
import time
import unittest
import zlib

from tests import SLACK
from yvsai.core import pngread


def chunk(tag: bytes, body: bytes) -> bytes:
    return (
        struct.pack(">I", len(body))
        + tag
        + body
        + struct.pack(">I", zlib.crc32(tag + body) & 0xFFFFFFFF)
    )


def _filter(kind: int, row: bytes, prev: bytes, bpp: int) -> bytes:
    out = bytearray(len(row))
    for i, x in enumerate(row):
        a = row[i - bpp] if i >= bpp else 0
        b = prev[i]
        c = prev[i - bpp] if i >= bpp else 0
        if kind == 0:
            p = 0
        elif kind == 1:
            p = a
        elif kind == 2:
            p = b
        elif kind == 3:
            p = (a + b) // 2
        else:
            pa, pb, pc = abs(b - c), abs(a - c), abs(a + b - 2 * c)
            p = a if pa <= pb and pa <= pc else b if pb <= pc else c
        out[i] = (x - p) & 255
    return bytes(out)


def encode(
    w: int,
    h: int,
    pixels: bytes,
    ctype: int = 2,
    filters=(0,),
    plte: bytes = b"",
    trns: bytes = b"",
    depth: int = 8,
    interlace: int = 0,
) -> bytes:
    """A PNG of `pixels` (rows of `w` pixels, packed as `ctype` says), each row
    filtered with the next filter from `filters` in turn."""
    bpp = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}[ctype]
    stride = w * bpp
    raw = bytearray()
    prev = bytes(stride)
    for r in range(h):
        row = pixels[r * stride : (r + 1) * stride]
        kind = filters[r % len(filters)]
        raw += bytes([kind]) + _filter(kind, row, prev, bpp)
        prev = row
    out = b"\x89PNG\r\n\x1a\n" + chunk(
        b"IHDR", struct.pack(">IIBBBBB", w, h, depth, ctype, 0, 0, interlace)
    )
    if plte:
        out += chunk(b"PLTE", plte)
    if trns:
        out += chunk(b"tRNS", trns)
    return (
        out + chunk(b"IDAT", zlib.compress(bytes(raw))) + chunk(b"IEND", b"")
    )


def gradient(w: int, h: int) -> bytes:
    """RGB with every channel moving, so a wrong predictor shows."""
    out = bytearray()
    for y in range(h):
        for x in range(w):
            out += bytes(((x * 37) & 255, (y * 53) & 255, (x * y) & 255))
    return bytes(out)


class EachFilterDecodes(unittest.TestCase):
    def test_every_filter_gives_the_pixels_back(self):
        w, h = 7, 5
        px = gradient(w, h)
        for kind in range(5):
            with self.subTest(filter=kind):
                got = pngread.thumbnail(
                    encode(w, h, px, filters=(kind,)), w, h
                )
                self.assertEqual((got.w, got.h), (w, h))
                self.assertEqual(got.rgb, px)

    def test_mixed_filters_row_by_row(self):
        w, h = 9, 10
        px = gradient(w, h)
        got = pngread.thumbnail(
            encode(w, h, px, filters=(4, 1, 2, 3, 0)), w, h
        )
        self.assertEqual(got.rgb, px)

    def test_every_filter_on_noise(self):
        # Noise reaches the predictor's ties, which a gradient does
        # not.
        import random

        rnd = random.Random(7)
        w, h = 32, 32
        px = bytes(rnd.randrange(256) for _ in range(w * h * 3))
        for kind in range(5):
            with self.subTest(filter=kind):
                got = pngread.thumbnail(
                    encode(w, h, px, filters=(kind,)), w, h
                )
                self.assertEqual(got.rgb, px)

    def test_a_shrunk_picture_is_the_same_whatever_the_filters(self):
        # Shrinking samples some rows and skips the rest, and a skipped
        # row that a sampled row's filter reads must still be read.
        w, h = 60, 90
        px = gradient(w, h)
        want = pngread.thumbnail(encode(w, h, px), 12, 9)
        for filters in ((2,), (3,), (4,), (4, 0, 2), (1, 3)):
            with self.subTest(filters=filters):
                got = pngread.thumbnail(
                    encode(w, h, px, filters=filters), 12, 9
                )
                self.assertEqual(got.rgb, want.rgb)

    def test_greyscale(self):
        px = bytes(range(0, 240, 10))  # 24 pixels, 6x4
        got = pngread.thumbnail(encode(6, 4, px, ctype=0), 6, 4)
        self.assertEqual(got.rgb, bytes(v for g in px for v in (g, g, g)))
        self.assertIsNone(got.alpha)

    def test_palette(self):
        plte = bytes((255, 0, 0, 0, 255, 0, 0, 0, 255))
        idx = bytes((0, 1, 2, 1))
        got = pngread.thumbnail(encode(2, 2, idx, ctype=3, plte=plte), 2, 2)
        self.assertEqual(
            got.rgb, bytes((255, 0, 0, 0, 255, 0, 0, 0, 255, 0, 255, 0))
        )

    def test_rgba_keeps_which_pixels_are_there(self):
        px = bytes((10, 20, 30, 255, 40, 50, 60, 0))
        got = pngread.thumbnail(encode(2, 1, px, ctype=6, filters=(4,)), 2, 1)
        self.assertEqual(got.rgb[:3], bytes((10, 20, 30)))
        self.assertEqual(got.alpha, bytes((1, 0)))

    def test_grey_with_alpha(self):
        px = bytes((200, 255, 100, 0))
        got = pngread.thumbnail(encode(2, 1, px, ctype=4), 2, 1)
        self.assertEqual(got.rgb[:3], bytes((200, 200, 200)))
        self.assertEqual(got.alpha, bytes((1, 0)))

    def test_palette_transparency(self):
        plte = bytes((255, 0, 0, 0, 255, 0))
        got = pngread.thumbnail(
            encode(2, 1, bytes((0, 1)), ctype=3, plte=plte, trns=b"\x00"),
            2,
            1,
        )
        self.assertEqual(got.alpha, bytes((0, 1)))


class ItShrinksToFit(unittest.TestCase):
    def test_the_aspect_is_kept(self):
        got = pngread.thumbnail(encode(400, 100, gradient(400, 100)), 80, 80)
        self.assertEqual((got.w, got.h), (80, 20))

    def test_it_never_grows_a_small_picture(self):
        got = pngread.thumbnail(encode(4, 3, gradient(4, 3)), 80, 80)
        self.assertEqual((got.w, got.h), (4, 3))

    def test_a_flat_colour_stays_that_colour(self):
        px = bytes((12, 200, 99)) * (64 * 32)
        got = pngread.thumbnail(encode(64, 32, px, filters=(1, 2)), 8, 4)
        self.assertEqual(
            set(zip(*[iter(got.rgb)] * 3, strict=True)), {(12, 200, 99)}
        )

    def test_it_averages_rather_than_picking_one_pixel(self):
        # Black and white columns, alternating: a picked pixel is one
        # of the two, an average is grey.
        row = b"".join(
            bytes((255, 255, 255)) if x % 2 else bytes(3) for x in range(64)
        )
        got = pngread.thumbnail(encode(64, 2, row * 2), 8, 2)
        for v in got.rgb:
            self.assertTrue(60 < v < 200, got.rgb)


class ItRefusesWhatItCannotRead(unittest.TestCase):
    def refused(self, data: bytes) -> str:
        with self.assertRaises(pngread.Refused) as cm:
            pngread.thumbnail(data, 80, 36)
        return str(cm.exception)

    def test_not_a_png(self):
        self.assertIn("not a PNG", self.refused(b"GIF89a" + bytes(40)))

    def test_empty(self):
        self.refused(b"")

    def test_a_header_with_no_pixels(self):
        # The present tests' fixture: a real IHDR and nothing after it.
        data = b"\x89PNG\r\n\x1a\n" + chunk(
            b"IHDR", struct.pack(">IIBBBBB", 1200, 800, 8, 6, 0, 0, 0)
        )
        self.refused(data + chunk(b"IEND", b""))

    def test_interlaced(self):
        data = encode(4, 4, gradient(4, 4), interlace=1)
        self.assertIn("interlaced", self.refused(data))

    def test_sixteen_bit(self):
        data = encode(4, 4, gradient(4, 4), depth=16)
        self.assertIn("16-bit", self.refused(data))

    def test_a_header_claiming_a_billion_pixels(self):
        data = b"\x89PNG\r\n\x1a\n" + chunk(
            b"IHDR", struct.pack(">IIBBBBB", 40000, 40000, 8, 2, 0, 0, 0)
        )
        self.refused(data + chunk(b"IDAT", zlib.compress(b"\0" * 64)))

    def test_a_chunk_longer_than_the_file(self):
        data = encode(4, 4, gradient(4, 4))
        cut = data[:33] + struct.pack(">I", 1 << 30) + data[37:60]
        self.refused(cut)

    def test_a_stream_that_ends_early(self):
        good = encode(8, 8, gradient(8, 8))
        raw = zlib.decompress(good[good.index(b"IDAT") + 4 : -16])
        short = encode(8, 8, gradient(8, 8))[:33] + chunk(
            b"IDAT", zlib.compress(raw[: len(raw) // 2])
        )
        self.refused(short + chunk(b"IEND", b""))

    def test_garbage_in_the_stream(self):
        data = (
            encode(4, 4, gradient(4, 4))[:33]
            + chunk(b"IDAT", b"\x78\x9cnot deflate at all")
            + chunk(b"IEND", b"")
        )
        self.refused(data)

    def test_a_bad_filter_byte(self):
        raw = b"".join(b"\x09" + bytes(12) for _ in range(4))
        data = (
            encode(4, 4, gradient(4, 4))[:33]
            + chunk(b"IDAT", zlib.compress(raw))
            + chunk(b"IEND", b"")
        )
        self.refused(data)


def chartlike(w: int, h: int, bpp: int = 4) -> bytes:
    """Flat ground with a grid, a stroke and a filled bar: long runs of one
    colour in the row above, which is a chart's shape and the case Paeth's fast
    path takes."""
    white = bytes((255, 255, 255, 255)[:bpp])
    grey = bytes((200, 200, 200, 255)[:bpp])
    blue = bytes((31, 119, 180, 255)[:bpp])
    red = bytes((214, 39, 40, 102)[:bpp])
    out = bytearray()
    for y in range(h):
        for x in range(w):
            if abs(y - (h // 2 + (x * 7) % 13 - 6)) <= 1:
                out += blue
            elif w // 3 <= x < w // 3 + 9 and y > h // 3:
                out += red
            elif x % 25 == 0 or y % 20 == 0:
                out += grey
            else:
                out += white
    return bytes(out)


class PaethOnAChart(unittest.TestCase):
    """Where the row above is one colour across a run, Paeth's predictor is the
    left byte and is run at C speed; the rest of the row is the byte loop."""

    def test_it_is_the_same_picture(self):
        for ctype, bpp in ((6, 4), (2, 3)):
            px = chartlike(120, 60, bpp)
            want = pngread.thumbnail(encode(120, 60, px, ctype=ctype), 120, 60)
            for filters in ((4,), (4, 2), (4, 1, 4, 0)):
                with self.subTest(ctype=ctype, filters=filters):
                    got = pngread.thumbnail(
                        encode(120, 60, px, ctype=ctype, filters=filters),
                        120,
                        60,
                    )
                    self.assertEqual(got.rgb, want.rgb)
                    self.assertEqual(got.alpha, want.alpha)

    def test_a_flat_row_above_is_many_times_quicker(self):
        import random

        rnd = random.Random(5)
        n = 4800
        flat = bytes((255, 255, 255, 255)) * (n // 4)
        raw = bytes(rnd.randrange(256) for _ in range(n))
        self.assertEqual(
            pngread._paeth(raw, flat, 4), pngread._paeth_each(raw, flat, 4)
        )
        t0 = time.perf_counter()
        for _ in range(20):
            pngread._paeth_each(raw, flat, 4)
        slow = time.perf_counter() - t0
        t0 = time.perf_counter()
        for _ in range(20):
            pngread._paeth(raw, flat, 4)
        quick = time.perf_counter() - t0
        self.assertLess(quick * 3, slow)

    def test_noise_above_is_still_right(self):
        import random

        rnd = random.Random(9)
        for bpp in (1, 2, 3, 4):
            prev = bytes(rnd.choice((0, 0, 0, 7)) for _ in range(400))
            raw = bytes(rnd.randrange(256) for _ in range(400))
            with self.subTest(bpp=bpp):
                self.assertEqual(
                    pngread._paeth(raw, prev, bpp),
                    pngread._paeth_each(raw, prev, bpp),
                )


class ABombIsBounded(unittest.TestCase):
    def test_a_stream_that_inflates_past_its_header_is_not_inflated(self):
        # A 2x2 picture whose IDAT inflates to 200 MB.
        bomb = zlib.compress(b"\0" * (200 * 1024 * 1024), 9)
        self.assertLess(len(bomb), 300_000)
        data = (
            b"\x89PNG\r\n\x1a\n"
            + chunk(b"IHDR", struct.pack(">IIBBBBB", 2, 2, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", bomb)
            + chunk(b"IEND", b"")
        )
        t0 = time.perf_counter()
        got = pngread.thumbnail(data, 80, 36)
        self.assertLess(time.perf_counter() - t0, 0.5 * SLACK)
        self.assertEqual((got.w, got.h), (2, 2))

    def test_a_header_past_the_raw_cap_is_refused_before_inflating(self):
        # 8,000 x 8,000 RGBA is 256 MB of rows: refused by arithmetic
        # on the header, with zlib never asked.
        data = (
            b"\x89PNG\r\n\x1a\n"
            + chunk(
                b"IHDR", struct.pack(">IIBBBBB", 8000, 8000, 8, 6, 0, 0, 0)
            )
            + chunk(b"IDAT", zlib.compress(b"\0" * 1024))
            + chunk(b"IEND", b"")
        )
        with self.assertRaises(pngread.Refused) as cm:
            pngread.thumbnail(data, 80, 36)
        self.assertIn("large", str(cm.exception))

    def test_slow_filters_past_the_work_budget_are_refused(self):
        # A Paeth-filtered picture costs a Python loop per byte.
        w, h = 600, 400
        stride = w * 3
        raw = b"".join(b"\x04" + bytes(stride) for _ in range(h))
        data = (
            b"\x89PNG\r\n\x1a\n"
            + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw))
            + chunk(b"IEND", b"")
        )
        t0 = time.perf_counter()
        with self.assertRaises(pngread.Refused):
            pngread.thumbnail(data, 80, 36, budget=100_000)
        self.assertLess(time.perf_counter() - t0, 0.5 * SLACK)
        # The control: the same picture inside the default budget
        # draws.
        got = pngread.thumbnail(data, 80, 36)
        self.assertEqual(got.w, 54)

    def test_a_screen_sized_capture_is_quick(self):
        # The private screen's own captures: 1568x980, every row filter
        # 0, which is how `x11.png` writes them.
        from yvsai.core.screen import x11

        w, h = 1568, 980
        data = x11.png(w, h, bytes((40, 40, 46)) * (w * h))
        t0 = time.perf_counter()
        got = pngread.thumbnail(data, 240, 36)
        self.assertLess(time.perf_counter() - t0, 1.0)
        self.assertEqual((got.w, got.h), (58, 36))


def white_with_lines(w: int, h: int, at: int) -> bytes:
    """White RGB with one black row and one black column at `at`: a one-pixel
    stroke, which an average across a box washes to grey."""
    out = bytearray()
    for y in range(h):
        for x in range(w):
            out += bytes(3) if at in (x, y) else b"\xff\xff\xff"
    return bytes(out)


class ItIsDecodedOnce(unittest.TestCase):
    """A picture is sampled more than once and inflating and unfiltering it
    again for each would double the slowest part of drawing a photograph."""

    def test_thumbnail_is_a_mean_sampling_of_the_fitted_size(self):
        # The control: the old door is the new one, byte for byte.
        data = encode(60, 90, gradient(60, 90), filters=(4, 1, 2))
        old = pngread.thumbnail(data, 12, 9)
        d = pngread.decode(data)
        self.assertEqual((d.w, d.h), (60, 90))
        new = d.sample(*pngread.fit(60, 90, 12, 9))
        self.assertEqual((new.w, new.h, new.rgb), (old.w, old.h, old.rgb))

    def test_reading_it_inflates_nothing(self):
        # The header is read where the picture is shown, on the turn's
        # thread, so a damaged or unsupported file is known before any
        # block is drawn
        from unittest import mock

        data = encode(40, 40, gradient(40, 40), filters=(4,))
        calls = []
        real = pngread._inflate

        def counting(*a):
            calls.append(1)
            return real(*a)

        with mock.patch.object(pngread, "_inflate", counting):
            d = pngread.decode(data)
            self.assertEqual((d.w, d.h, calls), (40, 40, []))
            d.points(10, 10)
            d.sample(10, 10)
        self.assertEqual(calls, [1])

    def test_a_header_refusal_comes_from_reading_it(self):
        data = encode(30, 20, gradient(30, 20), interlace=1)
        with self.assertRaises(pngread.Refused) as cm:
            pngread.decode(data)
        self.assertIn("interlaced", str(cm.exception))

    def test_a_bad_stream_is_refused_when_sampled(self):
        data = (
            b"\x89PNG\r\n\x1a\n"
            + chunk(b"IHDR", struct.pack(">IIBBBBB", 8, 8, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", b"not zlib at all")
            + chunk(b"IEND", b"")
        )
        d = pngread.decode(data)
        with self.assertRaises(pngread.Refused) as cm:
            d.points(4, 4)
        self.assertTrue(cm.exception.damaged)

    def test_a_second_sampling_unfilters_nothing_again(self):
        from unittest import mock

        data = encode(40, 40, gradient(40, 40), filters=(4,))
        d = pngread.decode(data)
        real = pngread._paeth
        calls = []

        def counting(*a):
            calls.append(1)
            return real(*a)

        with mock.patch.object(pngread, "_paeth", counting):
            d.points(10, 10)
            first = len(calls)
            d.sample(10, 10)
            d.sample(10, 10, ink=True)
        self.assertGreater(first, 0)
        self.assertLessEqual(len(calls), 40)

    def test_the_budget_holds_across_samplings(self):
        # Paeth on every row: what one sampling leaves of the budget is
        # all the next may spend.
        w, h = 200, 200
        data = encode(w, h, bytes(w * h * 3), filters=(4,))
        stride = w * 3
        d = pngread.decode(data, budget=int(stride * 1.5 * h // 2))
        d.sample(10, 1, points=1)  # half the rows, inside it
        with self.assertRaises(pngread.Refused):
            d.sample(200, 200, points=1)  # every row: past what is left


class InkKeepsAThinStroke(unittest.TestCase):
    """Averaged, a one-pixel line in a ten-pixel box is a tenth of the box and
    comes out nearly white; a chart's axes and its data lines go with it."""

    def test_the_mean_washes_it_out_and_ink_keeps_it(self):
        data = encode(60, 60, white_with_lines(60, 60, 31))
        d = pngread.decode(data)
        mean = d.sample(6, 6, points=10)
        ink = d.sample(6, 6, points=10, ink=True)
        # Box (3, 3) holds the crossing; box (3, 0) the column alone.
        for x, y in ((3, 3), (3, 0), (0, 3)):
            i = 3 * (y * 6 + x)
            with self.subTest(box=(x, y)):
                self.assertGreater(min(mean.rgb[i : i + 3]), 200)
                self.assertLess(max(ink.rgb[i : i + 3]), 64)
        # A box the stroke does not touch is white either way.
        self.assertEqual(ink.rgb[:3], b"\xff\xff\xff")

    def test_a_smooth_picture_is_left_as_the_mean(self):
        g = bytearray()
        for y in range(60):
            for x in range(60):
                g += bytes((x * 2, y * 2, 100))
        d = pngread.decode(encode(60, 60, bytes(g)))
        self.assertEqual(
            d.sample(6, 6, points=4, ink=True).rgb,
            d.sample(6, 6, points=4).rgb,
        )

    def test_a_stroke_over_nothing_is_kept(self):
        # A chart saved with a transparent ground: its lines are the
        # only pixels there.
        row = b"".join(
            bytes((200, 0, 0, 255)) if x == 10 else bytes(4) for x in range(20)
        )
        d = pngread.decode(encode(20, 20, row * 20, ctype=6))
        mean = d.sample(4, 4, points=5)
        ink = d.sample(4, 4, points=5, ink=True)
        self.assertEqual(mean.alpha, bytes(16))
        self.assertEqual(ink.alpha, bytes((0, 0, 1, 0) * 4))
        self.assertEqual(ink.rgb[6:9], bytes((200, 0, 0)))


class PointsAreNotAveraged(unittest.TestCase):
    def test_each_is_one_pixel_of_the_picture(self):
        # Alternating black and white columns: an average is grey, a
        # point is one or the other.
        row = b"".join(
            bytes((255, 255, 255)) if x % 2 else bytes(3) for x in range(64)
        )
        got = pngread.decode(encode(64, 2, row * 2)).points(8, 2)
        self.assertEqual((got.w, got.h), (8, 2))
        self.assertTrue(set(got.rgb) <= {0, 255}, got.rgb)


if __name__ == "__main__":
    unittest.main()
