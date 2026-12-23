"""A PNG read with `zlib` and `struct`, into a thumbnail, bounded first."""

from __future__ import annotations

import itertools
import math
import operator
import re
import struct
import zlib
from dataclasses import dataclass

SIGNATURE = b"\x89PNG\r\n\x1a\n"

# A side past this is refused off the header. Twice the largest screen this
# program makes, and past any figure a plotting library writes.
MAX_EDGE = 8192

# Inflated rows, filter bytes included. 2048×2048 RGBA is 16 MB.
RAW_CAP = 16 * 1024 * 1024

# Work, in bytes the slow predictors touch; the cheap ones are priced in the
# same unit at a fraction (`_COST`).
BUDGET = 2_500_000

# Samples per output pixel, per axis, at most. Three by three averages away a
# one-pixel stroke instead of picking it or missing it.
_SAMPLES = 3

_CHANNELS = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}

# What a row's filter costs per byte, in BUDGET's unit.
_COST = {0: 0.0, 1: 0.05, 2: 0.01, 3: 1.0, 4: 1.0}


class Refused(ValueError):
    """A picture this will not draw, and the sentence that says why."""

    def __init__(self, reason: str, damaged: bool = False) -> None:
        super().__init__(reason)
        self.damaged = damaged


@dataclass(frozen=True)
class Pixels:
    """A thumbnail: `w`×`h` pixels, `rgb` packed three bytes each, and `alpha`
    one byte each (1 shown, 0 not) or None when every pixel is shown."""

    w: int
    h: int
    rgb: bytes
    alpha: bytes | None = None


@dataclass(frozen=True)
class _Header:
    w: int
    h: int
    depth: int
    ctype: int
    interlace: int


def _chunks(data: bytes):
    """(type, body) for each chunk, every length checked against the file
    before it is sliced."""
    if data[:8] != SIGNATURE:
        raise Refused("not a PNG")
    i, n = 8, len(data)
    while i + 8 <= n:
        (length,) = struct.unpack(">I", data[i : i + 4])
        tag = data[i + 4 : i + 8]
        end = i + 8 + length
        if end + 4 > n:
            raise Refused(
                "a chunk runs past the end of the file", damaged=True
            )
        yield tag, data[i + 8 : end]
        if tag == b"IEND":
            return
        i = end + 4


def _read(data: bytes):
    head = None
    plte = trns = b""
    idat: list[bytes] = []
    for tag, body in _chunks(data):
        if tag == b"IHDR":
            if len(body) != 13:
                raise Refused("a malformed header", damaged=True)
            w, h, depth, ctype, comp, filt, lace = struct.unpack(
                ">IIBBBBB", body
            )
            if comp or filt:
                raise Refused("an unknown compression", damaged=True)
            head = _Header(w, h, depth, ctype, lace)
        elif tag == b"PLTE":
            plte = body
        elif tag == b"tRNS":
            trns = body
        elif tag == b"IDAT":
            idat.append(body)
    if head is None:
        raise Refused("no header", damaged=True)
    if not idat:
        raise Refused("no pixels", damaged=True)
    return head, plte, trns, b"".join(idat)


def _check(head: _Header) -> tuple[int, int]:
    """(bytes a pixel, bytes a row), or Refused."""
    if not (1 <= head.w <= MAX_EDGE and 1 <= head.h <= MAX_EDGE):
        raise Refused(f"too large to draw ({head.w}×{head.h})")
    if head.interlace:
        raise Refused("interlaced")
    if head.ctype not in _CHANNELS:
        raise Refused("an unknown colour type")
    if head.depth != 8:
        raise Refused(f"{head.depth}-bit")
    bpp = _CHANNELS[head.ctype]
    stride = head.w * bpp
    if head.h * (stride + 1) > RAW_CAP:
        raise Refused(f"too large to draw ({head.w}×{head.h})")
    return bpp, stride


def _inflate(idat: bytes, want: int) -> bytes:
    """Exactly `want` bytes of the stream, or Refused."""
    d = zlib.decompressobj()
    try:
        out = d.decompress(idat, want)
    except zlib.error:
        raise Refused("damaged pixel data", damaged=True) from None
    if len(out) < want:
        raise Refused("the pixel data ends early", damaged=True)
    return out


# Masks for the Up filter's two half-additions, by row length. A carry out of a
# byte lands in the zeroed byte beside it and is masked away.
_MASKS: dict[int, tuple[int, int]] = {}


def _masks(n: int) -> tuple[int, int]:
    m = _MASKS.get(n)
    if m is None:
        even = int.from_bytes((b"\xff\x00" * (n // 2 + 1))[:n], "little")
        odd = int.from_bytes((b"\x00\xff" * (n // 2 + 1))[:n], "little")
        m = _MASKS[n] = (even, odd)
    return m


def _up(row: bytes, prev: bytes) -> bytes:
    n = len(row)
    even, odd = _masks(n)
    a = int.from_bytes(row, "little")
    b = int.from_bytes(prev, "little")
    s = (((a & even) + (b & even)) & even) | (((a & odd) + (b & odd)) & odd)
    return s.to_bytes(n, "little")


def _sub(row: bytes, bpp: int) -> bytes:
    out = bytearray(len(row))
    for c in range(bpp):
        lane = row[c::bpp]
        sums = list(itertools.accumulate(lane))
        # A running sum of at most 8192 bytes fits in 32 bits; its low
        # byte is the sum modulo 256.
        out[c::bpp] = struct.pack(f"<{len(sums)}I", *sums)[::4]
    return bytes(out)


def _average(row: bytes, prev: bytes, bpp: int) -> bytes:
    out = bytearray(row)
    for i in range(len(out)):
        a = out[i - bpp] if i >= bpp else 0
        out[i] = (out[i] + ((a + prev[i]) >> 1)) & 255
    return bytes(out)


def _paeth_span(out: bytearray, prev: bytes, bpp: int, lo: int, hi: int):
    """Paeth over `out[lo:hi]`, in place: `out` holds the decoded bytes before
    `lo` and the filtered ones from it."""
    for i in range(lo, hi):
        a = out[i - bpp]
        b = prev[i]
        c = prev[i - bpp]
        pa = b - c
        pb = a - c
        pc = pa + pb
        if pa < 0:
            pa = -pa
        if pb < 0:
            pb = -pb
        if pc < 0:
            pc = -pc
        if pa <= pb and pa <= pc:
            p = a
        elif pb <= pc:
            p = b
        else:
            p = c
        out[i] = (out[i] + p) & 255


def _paeth_each(row: bytes, prev: bytes, bpp: int) -> bytes:
    """Paeth a byte at a time: the definition, and what `_paeth` is held to."""
    out = bytearray(row)
    for i in range(min(bpp, len(out))):
        out[i] = (out[i] + prev[i]) & 255
    _paeth_span(out, prev, bpp, bpp, len(out))
    return bytes(out)


# A run of the row above shorter than this is left to the byte loop: setting up
# its lanes costs more than the bytes it would save.
_RUN = 32
_SAME_RUN = re.compile(rb"\x00{%d,}" % _RUN)


def _paeth(row: bytes, prev: bytes, bpp: int) -> bytes:
    """Paeth, at C speed wherever the row above is one colour."""
    n = len(row)
    if n <= bpp:
        return _paeth_each(row, prev, bpp)
    out = bytearray(row)
    for i in range(bpp):
        out[i] = (out[i] + prev[i]) & 255
    same = (
        int.from_bytes(prev[bpp:], "little")
        ^ int.from_bytes(prev[:-bpp], "little")
    ).to_bytes(n - bpp, "little")
    done = bpp
    for m in _SAME_RUN.finditer(same):
        lo, hi = m.start() + bpp, m.end() + bpp
        _paeth_span(out, prev, bpp, done, lo)
        for k in range(lo, lo + bpp):
            lane = out[k:hi:bpp]
            sums = list(itertools.accumulate(lane, initial=out[k - bpp]))
            # At most 8,193 bytes a lane: the sum fits 32 bits, and
            # its low byte is the sum modulo 256.
            out[k:hi:bpp] = struct.pack(f"<{len(lane)}I", *sums[1:])[::4]
        done = hi
    _paeth_span(out, prev, bpp, done, n)
    return bytes(out)


def fit(w: int, h: int, max_w: int, max_h: int) -> tuple[int, int]:
    """`w`×`h` shrunk to fit `max_w`×`max_h`, its shape kept, never grown."""
    scale = min(max_w / w, max_h / h, 1.0)
    return max(1, round(w * scale)), max(1, round(h * scale))


def _points(src: int, out: int, n: int = _SAMPLES) -> list[list[int]]:
    """For each output index, the source indices it samples: `n` spread across
    its span, fewer where the span is narrower than that."""
    n = min(n, max(1, math.ceil(src / out)))
    span = src / out
    return [
        sorted(
            {min(src - 1, int((o + (k + 0.5) / n) * span)) for k in range(n)}
        )
        for o in range(out)
    ]


# A sample is shown when its alpha is at least half.
_HALF = bytes(1 if a >= 128 else 0 for a in range(256))


def _getter(idx: list[int]):
    """A C-speed gather of `idx` out of a row, always a tuple."""
    if len(idx) == 1:
        (i,) = idx
        return lambda line: (line[i],)
    return operator.itemgetter(*idx)


class Decoded:
    def __init__(self, data: bytes, budget: int = BUDGET) -> None:
        # The header and the chunks are read here, which is cheap and
        # is where most refusals are; the stream is inflated at the
        # first sampling, which is not.
        head, plte, trns, idat = _read(data or b"")
        bpp, stride = _check(head)
        if head.ctype == 3 and not plte:
            raise Refused("a palette picture with no palette", damaged=True)
        self.head, self.bpp, self.stride = head, bpp, stride
        self.plte, self.trns = plte, trns
        self._idat: bytes | None = idat
        self._raw = self._filt = b""
        self._rows: dict[int, bytes] = {}
        self._left = float(budget)

    def _inflated(self) -> None:
        if self._idat is None:
            return
        head, stride = self.head, self.stride
        raw = _inflate(self._idat, head.h * (stride + 1))
        filt = raw[:: stride + 1]
        if any(f > 4 for f in filt):
            raise Refused("damaged pixel data", damaged=True)
        self._raw, self._filt, self._idat = raw, filt, None

    @property
    def w(self) -> int:
        return self.head.w

    @property
    def h(self) -> int:
        return self.head.h

    def _unfilter(self, wanted) -> None:
        """Every row in `wanted`, and the row above any whose filter reads it,
        walked up from the bottom so one pass settles the chain."""
        self._inflated()
        h, rows, filt = self.head.h, self._rows, self._filt
        need = bytearray(h)
        for r in wanted:
            need[r] = 1
        for r in range(h - 1, 0, -1):
            if need[r] and r not in rows and filt[r] in (2, 3, 4):
                need[r - 1] = 1
        new = [r for r in range(h) if need[r] and r not in rows]
        cost = sum(_COST[filt[r]] for r in new) * self.stride
        if cost > self._left:
            raise Refused(
                f"too large to draw quickly ({self.head.w}×{self.head.h})"
            )
        self._left -= cost
        stride, bpp, raw = self.stride, self.bpp, self._raw
        zero = bytes(stride)
        for r in new:
            lo = r * (stride + 1) + 1
            line = raw[lo : lo + stride]
            f = filt[r]
            if f == 1:
                line = _sub(line, bpp)
            elif f:
                prev = rows[r - 1] if r else zero
                if f == 2:
                    line = _up(line, prev)
                elif f == 3:
                    line = _average(line, prev, bpp)
                else:
                    line = _paeth(line, prev, bpp)
            rows[r] = line

    def _gatherer(self, xs: list[int]):
        """A function from a row to (r, g, b, shown) for the pixels at `xs`:
        three byte strings of channel values and one of 0/1, or None where
        every one is shown."""
        head, bpp, plte, trns = self.head, self.bpp, self.plte, self.trns
        t = head.ctype
        if t == 3:
            n = len(plte) // 3
            pr = bytes(plte[3 * k] if k < n else 0 for k in range(256))
            pg = bytes(plte[3 * k + 1] if k < n else 0 for k in range(256))
            pb = bytes(plte[3 * k + 2] if k < n else 0 for k in range(256))
            ps = bytes(
                1 if k < n and (k >= len(trns) or trns[k] >= 128) else 0
                for k in range(256)
            )
            key = _getter(xs)

            def palette(line):
                k = bytes(key(line))
                s = k.translate(ps)
                return (
                    k.translate(pr),
                    k.translate(pg),
                    k.translate(pb),
                    None if 0 not in s else s,
                )

            return palette
        if t in (0, 4):
            grey = _getter([x * bpp for x in xs])
            alpha = _getter([x * bpp + 1 for x in xs]) if t == 4 else None
            table = None
            if t == 0 and len(trns) == 2:
                (k,) = struct.unpack(">H", trns)
                table = bytes(0 if v == k else 1 for v in range(256))

            def greys(line):
                v = bytes(grey(line))
                if alpha is not None:
                    s = bytes(alpha(line)).translate(_HALF)
                elif table is not None:
                    s = v.translate(table)
                else:
                    s = None
                return v, v, v, None if s is None or 0 not in s else s

            return greys
        red = _getter([x * bpp for x in xs])
        green = _getter([x * bpp + 1 for x in xs])
        blue = _getter([x * bpp + 2 for x in xs])
        alpha = _getter([x * bpp + 3 for x in xs]) if t == 6 else None
        key = (
            struct.unpack(">HHH", trns) if t == 2 and len(trns) == 6 else None
        )

        def colours(line):
            r, g, b = bytes(red(line)), bytes(green(line)), bytes(blue(line))
            if alpha is not None:
                s = bytes(alpha(line)).translate(_HALF)
            elif key is not None:
                s = bytes(
                    0 if p == key else 1 for p in zip(r, g, b, strict=True)
                )
            else:
                return r, g, b, None
            return r, g, b, None if 0 not in s else s

        return colours

    def points(self, w: int, h: int) -> Pixels:
        """One pixel of the picture for each of `w`×`h`, the one at the middle
        of its box, never averaged: what a classifier reads, since an average
        turns every hard edge into a soft step."""
        return self.sample(w, h, points=1)

    def sample(
        self, w: int, h: int, *, points: int = _SAMPLES, ink: bool = False
    ) -> Pixels:
        """The picture at exactly `w`×`h`, each pixel from up to `points` by
        `points` samples across its box."""
        cols = _points(self.head.w, w, points)
        rows = _points(self.head.h, h, points)
        self._unfilter({r for group in rows for r in group})
        xs = [x for group in cols for x in group]
        bounds = []
        k = 0
        for group in cols:
            bounds.append((k, k + len(group)))
            k += len(group)
        gather = self._gatherer(xs)
        got = {r: gather(self._rows[r]) for group in rows for r in group}
        rgb = bytearray()
        alpha = bytearray()
        for group in rows:
            gs = [got[r] for r in group]
            for k0, k1 in bounds:
                seen = (k1 - k0) * len(gs)
                if all(s is None or 0 not in s[k0:k1] for _r, _g, _b, s in gs):
                    rs = b"".join(r[k0:k1] for r, _g, _b, _s in gs)
                    gg = b"".join(g[k0:k1] for _r, g, _b, _s in gs)
                    bs = b"".join(b[k0:k1] for _r, _g, b, _s in gs)
                else:
                    rs, gg, bs = bytearray(), bytearray(), bytearray()
                    for r, g, b, s in gs:
                        if s is None:
                            rs += r[k0:k1]
                            gg += g[k0:k1]
                            bs += b[k0:k1]
                        else:
                            m = s[k0:k1]
                            rs += bytes(itertools.compress(r[k0:k1], m))
                            gg += bytes(itertools.compress(g[k0:k1], m))
                            bs += bytes(itertools.compress(b[k0:k1], m))
                n = len(rs)
                if not n:
                    rgb += b"\0\0\0"
                elif ink and (
                    max(rs) - min(rs) >= INK_SPREAD
                    or max(gg) - min(gg) >= INK_SPREAD
                    or max(bs) - min(bs) >= INK_SPREAD
                ):
                    rgb += _ink(rs, gg, bs)
                else:
                    rgb += bytes((sum(rs) // n, sum(gg) // n, sum(bs) // n))
                # Shown when at least half of what it stands
                # for is
                alpha.append(1 if n * 2 >= seen or (ink and n) else 0)
        every = all(alpha)
        return Pixels(w, h, bytes(rgb), None if every else bytes(alpha))


# How far a box's samples must spread, in one channel, for `ink` to pick a
# stroke out of it rather than average it away.
INK_SPREAD = 64


def _ink(rs: bytes, gs: bytes, bs: bytes) -> bytes:
    """The stroke among a box's samples: those farther from the mean than half
    the farthest, averaged."""
    n = len(rs)
    mr, mg, mb = sum(rs) / n, sum(gs) / n, sum(bs) / n
    d = [
        abs(r - mr) + abs(g - mg) + abs(b - mb)
        for r, g, b in zip(rs, gs, bs, strict=True)
    ]
    far = max(d)
    sel = [i for i, v in enumerate(d) if v * 2 >= far]
    k = len(sel)
    return bytes(
        (
            sum(rs[i] for i in sel) // k,
            sum(gs[i] for i in sel) // k,
            sum(bs[i] for i in sel) // k,
        )
    )


def decode(data: bytes, budget: int = BUDGET) -> Decoded:
    """`data` read and inflated, ready to sample, or `Refused`."""
    return Decoded(data, budget)


def thumbnail(
    data: bytes, max_w: int, max_h: int, budget: int = BUDGET
) -> Pixels:
    """The picture in `data`, shrunk to fit `max_w`×`max_h` with its shape kept
    and never grown, or `Refused`."""
    d = Decoded(data, budget)
    return d.sample(*fit(d.w, d.h, max_w, max_h))
