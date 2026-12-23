#!/usr/bin/env python3
"""Redraw the startup sigil and print it as the constant render.py holds."""

from __future__ import annotations

import argparse
import math
import subprocess
import sys

SS = 4  # supersample factor: draw here, average down to the dot grid

DOTS = 80  # 20 braille rows
THRESHOLD = 0.40

# Braille dot bits, by (row, column) within the 2x4 cell.
_BRAILLE = [[0x01, 0x08], [0x02, 0x10], [0x04, 0x20], [0x40, 0x80]]


class Canvas:
    """A supersampled coverage grid."""

    def __init__(self, dw: int, dh: int):
        self.dw, self.dh = dw, dh
        self.w, self.h = dw * SS, dh * SS
        self.g = [[0.0] * self.w for _ in range(self.h)]

    def disc(self, cx: float, cy: float, r: float) -> None:
        cx, cy, r = cx * SS, cy * SS, r * SS
        for y in range(max(0, int(cy - r - 1)), min(self.h, int(cy + r + 2))):
            row = self.g[y]
            for x in range(
                max(0, int(cx - r - 1)), min(self.w, int(cx + r + 2))
            ):
                if math.hypot(x - cx, y - cy) <= r:
                    row[x] = 1.0

    def poly(self, pts: list[tuple[float, float]]) -> None:
        """Scanline fill."""
        pts = [(x * SS, y * SS) for x, y in pts]
        ys = [p[1] for p in pts]
        for y in range(max(0, int(min(ys))), min(self.h, int(max(ys)) + 1)):
            xs = []
            for i in range(len(pts)):
                x1, y1 = pts[i]
                x2, y2 = pts[(i + 1) % len(pts)]
                if (y1 <= y < y2) or (y2 <= y < y1):
                    xs.append(x1 + (y - y1) * (x2 - x1) / (y2 - y1))
            xs.sort()
            for j in range(0, len(xs) - 1, 2):
                for x in range(
                    max(0, int(xs[j])), min(self.w, int(xs[j + 1]) + 1)
                ):
                    self.g[y][x] = 1.0

    def coverage(self) -> list[list[float]]:
        """Box-filter down to the dot grid."""
        n = SS * SS
        out = []
        for dy in range(self.dh):
            row = []
            for dx in range(self.dw):
                s = 0.0
                for y in range(dy * SS, dy * SS + SS):
                    g = self.g[y]
                    for x in range(dx * SS, dx * SS + SS):
                        s += g[x]
                row.append(s / n)
            out.append(row)
        return out


def line(c: Canvas, a, b, w: float) -> None:
    (x0, y0), (x1, y1) = a, b
    n = int(max(abs(x1 - x0), abs(y1 - y0)) * 8) + 2
    for i in range(n + 1):
        t = i / n
        c.disc(x0 + (x1 - x0) * t, y0 + (y1 - y0) * t, w)


def sigil(d: int) -> Canvas:
    """The Fool: a spiral pupil in an eye, inside a faceted eight-point star,
    with the loose dashes the source sigils carry outside their points."""
    c = Canvas(d, d)
    cx = cy = (d - 1) / 2
    r = d * 0.365
    w = d * 0.0125
    long_, short, valley = r * 0.96, r * 0.72, r * 0.52

    pts = []
    for k in range(16):
        a = -math.pi / 2 + k * math.pi / 8
        rk = (long_ if k % 4 == 0 else short) if k % 2 == 0 else valley
        pts.append((cx + rk * math.cos(a), cy + rk * math.sin(a)))
    c.poly(pts)

    for k in range(0, 16, 2):
        a = -math.pi / 2 + k * math.pi / 8
        r0 = (long_ if k % 4 == 0 else short) * 1.13
        r1 = r0 + r * 0.13
        line(
            c,
            (cx + r0 * math.cos(a), cy + r0 * math.sin(a)),
            (cx + r1 * math.cos(a), cy + r1 * math.sin(a)),
            w * 1.6,
        )

    # The eye is cut OUT of the plates, so the star reads as one mass with
    # a hole in it rather than as an eye sitting on top of a star.
    ew, eh = r * 0.64, r * 0.345
    for y in range(c.h):
        for x in range(c.w):
            dx, dy = x / SS - cx, y / SS - cy
            if abs(dx) > ew:
                continue
            if abs(dy) <= eh * (1 - (dx / ew) ** 2) ** 0.62:
                c.g[y][x] = 0.0

    sr, a, prev = r * 0.245, 0.0, None
    while a < 2.6 * math.pi:
        rr = sr * a / (2.6 * math.pi)
        p = (
            cx + rr * math.cos(a - math.pi / 2),
            cy + rr * math.sin(a - math.pi / 2),
        )
        if prev:
            line(c, prev, p, w * 1.25)
        prev = p
        a += 0.05
    return c


def braille(cov: list[list[float]], thr: float = 0.40) -> list[str]:
    dh, dw = len(cov), len(cov[0])
    out = []
    for cy in range(0, dh, 4):
        row = []
        for cx in range(0, dw, 2):
            bits = 0
            for j in range(4):
                for i in range(2):
                    y, x = cy + j, cx + i
                    if y < dh and x < dw and cov[y][x] >= thr:
                        bits |= _BRAILLE[j][i]
            row.append(chr(0x2800 + bits))
        # Trailing blanks are stripped and U+2800 is replaced with a
        # space: the constant reads better in the source, and prints
        # identically.
        out.append("".join(row).rstrip("⠀ ").replace("⠀", " "))
    return out


# ------------------------------------------------- the dragon, and why not


def png(c: Canvas, path: str) -> None:
    """Write the supersampled grid so the shape can actually be looked at."""
    hdr = f"P5\n{c.w} {c.h}\n255\n".encode()
    body = bytes(
        int(255 * min(1.0, c.g[y][x])) for y in range(c.h) for x in range(c.w)
    )
    subprocess.run(
        ["convert", "pgm:-", "-scale", "300%", path],
        input=hdr + body,
        check=True,
    )


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument(
        "--dots",
        type=int,
        default=DOTS,
        help="square dot grid; 80 is what ships (20 rows of braille)",
    )
    ap.add_argument("--threshold", type=float, default=THRESHOLD)
    ap.add_argument("--png", help="also write the high-res shape here")
    a = ap.parse_args()

    c = sigil(a.dots)
    rows = braille(c.coverage(), a.threshold)
    if a.png:
        png(c, a.png)
        print(f"# wrote {a.png}", file=sys.stderr)

    print(f"# {len(rows)} rows x {max(len(r) for r in rows)} cols")
    print("_SIGIL = (")
    for r in rows:
        print(f'    "{r}",')
    print(")")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
