#!/usr/bin/env python3
"""The program that draws the three notification sounds."""

from __future__ import annotations

import argparse
import array
import math
import wave
from pathlib import Path

RATE = 44100

# C# minor. Equal temperament off A440, written out rather than computed so the
# intervals can be read.
CS3 = 138.59
GS4 = 415.30
CS5 = 554.37
E5 = 659.26
F5 = 698.46  # E#: the picardy third, spelled as the ear hears it
GS5 = 830.61
CS6 = 1108.73
E6 = 1318.51
FS6 = 1479.98
CS7 = 2217.46

# Peak the finished file is scaled to.
PEAK = 0.42


# --------------------------------------------------------------------- voices

# A voice is what a struck note sounds like: which partials sound, how loud
# each is relative to the fundamental, and how fast each one dies.
VOICES = {
    # Celesta under a cathedral.
    "fog": {
        "partials": [
            (1.0, 1.00, 1.00),
            (2.00, 0.38, 0.70),
            (2.76, 0.22, 0.50),
            (4.07, 0.10, 0.36),
            (5.40, 0.06, 0.28),
            (8.93, 0.03, 0.20),
        ],
        "attack": 0.003,
        "decay": 0.62,
        "detune": 0.0009,
        "room": 0.62,
        "hall": 1.35,
    },
    # The same gesture with the room and the weight pulled back: a music
    # box rather than a cathedral.
    "mist": {
        "partials": [
            (1.0, 1.00, 1.00),
            (2.00, 0.30, 0.60),
            (2.76, 0.14, 0.42),
            (5.40, 0.05, 0.26),
        ],
        "attack": 0.002,
        "decay": 0.44,
        "detune": 0.0006,
        "room": 0.34,
        "hall": 1.0,
    },
}

# The pedal is a different instrument, not the bell an octave down
PEDAL = {
    "partials": [
        (1.0, 1.00, 1.00),
        (2.0, 0.45, 0.95),
        (3.0, 0.22, 0.88),
        (4.0, 0.12, 0.80),
        (5.0, 0.06, 0.72),
    ],
    # Short for a pedal, and the number is a consequence rather than a
    # taste
    "attack": 0.075,
    "decay": 0.40,
    "detune": 0.0022,
}


def strike(buf, at: float, freq: float, dur: float, gain: float, v: dict):
    """Add one struck note to `buf`, in place."""
    start = int(at * RATE)
    # Six time constants is -52 dB, under the noise floor of anything this
    # will be played through.
    span = int(dur * v["decay"] * 6 * RATE)
    attack = max(1, int(v["attack"] * RATE))
    detune = v["detune"]

    # Two extra oscillators either side.
    voices = [
        (freq, 0.6),
        (freq * (1 + detune), 0.3),
        (freq * (1 - detune), 0.3),
    ]

    for i in range(span):
        n = start + i
        if n >= len(buf):
            break
        t = i / RATE
        # Raised cosine in, so there is no click and no thump. A linear
        # ramp of the same length is audibly a click at 3ms.
        env = 0.5 - 0.5 * math.cos(math.pi * min(1.0, i / attack))
        s = 0.0
        for base, vgain in voices:
            for ratio, amp, dscale in v["partials"]:
                tau = dur * v["decay"] * dscale
                s += (
                    amp
                    * vgain
                    * math.exp(-t / tau)
                    * math.sin(2 * math.pi * base * ratio * t)
                )
        buf[n] += gain * env * s


# The sonata's cell, and the reason these sound like the show rather than like
# a notification.
_CELL = (GS4, CS5, E5)


def ripple(buf, at: float, gain: float, v: dict, times: int = 2):
    """The Moonlight triplet, quietly, underneath."""
    step = 0.055
    for r in range(times):
        for i, f in enumerate(_CELL):
            strike(buf, at + (r * 3 + i) * step, f, 0.16, gain, v)


# ---------------------------------------------------------------------- room

# Schroeder's combs, in samples at 44.1k. Mutually prime lengths, so the echoes
# never line up into a single audible repeat.
_COMBS = ((1557, 0.78), (1617, 0.76), (1491, 0.79), (1422, 0.75))
_ALLPASS = (225, 556)


def reverberate(buf, wet: float, hall: float = 1.0):
    """A room, mixed in at `wet`."""
    if wet <= 0:
        return
    n = len(buf)
    tail = array.array("d", bytes(8 * n))
    for length, feedback in _COMBS:
        length = int(length * hall)
        delay = array.array("d", bytes(8 * length))
        idx = 0
        for i in range(n):
            out = delay[idx]
            delay[idx] = buf[i] + out * feedback
            idx = (idx + 1) % length
            tail[i] += out * 0.25
    for length in _ALLPASS:
        length = int(length * hall)
        delay = array.array("d", bytes(8 * length))
        idx = 0
        g = 0.5
        for i in range(n):
            out = delay[idx]
            v = tail[i] + out * g
            delay[idx] = v
            tail[i] = out - g * v
            idx = (idx + 1) % length
    for i in range(n):
        buf[i] += tail[i] * wet


# ------------------------------------------------------------------ contours


def _canvas(seconds: float):
    return array.array("d", bytes(8 * int(seconds * RATE)))


def query(v: dict):
    """Rising fourths off the sonata's cell, hanging on a suspension."""
    buf = _canvas(1.8)
    ripple(buf, 0.0, 0.10, v)
    strike(buf, 0.00, GS5, 0.24, 0.70, v)
    strike(buf, 0.10, CS6, 0.28, 0.85, v)
    strike(buf, 0.21, FS6, 0.40, 1.00, v)
    return buf


def gate(v: dict):
    """A bare fifth struck twice, over an organ pedal."""
    buf = _canvas(2.3)
    strike(buf, 0.00, CS3, 0.85, 0.30, PEDAL)
    for at, g in ((0.00, 0.90), (0.21, 0.78)):
        strike(buf, at, CS5, 0.26, g, v)
        strike(buf, at, GS5, 0.26, g * 0.80, v)
    strike(buf, 0.21, CS6, 0.30, 0.34, v)
    return buf


def settle(v: dict):
    """The minor triad down, then the picardy third."""
    buf = _canvas(2.8)
    ripple(buf, 0.0, 0.09, v)
    strike(buf, 0.00, E6, 0.22, 0.62, v)
    strike(buf, 0.09, CS6, 0.24, 0.72, v)
    strike(buf, 0.18, GS5, 0.26, 0.80, v)
    strike(buf, 0.31, CS3, 0.95, 0.26, PEDAL)
    strike(buf, 0.31, CS5, 0.52, 0.80, v)
    strike(buf, 0.31, F5, 0.52, 0.66, v)
    strike(buf, 0.31, GS5, 0.52, 0.60, v)
    strike(buf, 0.33, CS7, 0.34, 0.22, v)
    return buf


CONTOURS = {"query": query, "gate": gate, "settle": settle}


# ------------------------------------------------------------------- writing


# Where the file is cut, relative to its own peak. -60 dB is below what any
# speaker reproduces and well below a room's noise floor
SILENCE = 10 ** (-60 / 20)


def finish(buf, v: dict) -> bytes:
    reverberate(buf, v["room"], v["hall"])
    peak = max((abs(x) for x in buf), default=0.0) or 1.0
    scale = PEAK / peak
    fade = int(0.040 * RATE)
    floor = peak * SILENCE
    cut = len(buf)
    while cut > 1 and abs(buf[cut - 1]) < floor:
        cut -= 1
    buf = buf[: min(len(buf), cut + fade)]
    n = len(buf)
    out = array.array("h", bytes(2 * n))
    for i in range(n):
        s = buf[i] * scale
        if i > n - fade:
            s *= (n - i) / fade
        out[i] = max(-32768, min(32767, int(s * 32767)))
    return out.tobytes()


def write_wav(path: Path, pcm: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes(pcm)


def render(family: str, name: str) -> bytes:
    v = VOICES[family]
    return finish(CONTOURS[name](v), v)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--family", default="fog", choices=sorted(VOICES))
    ap.add_argument("--out", default="src/yvsai/data/sounds")
    ap.add_argument(
        "--all", action="store_true", help="render every family, for choosing"
    )
    args = ap.parse_args()

    out = Path(args.out)
    families = sorted(VOICES) if args.all else [args.family]
    for fam in families:
        for name in CONTOURS:
            pcm = render(fam, name)
            stem = f"{fam}-{name}" if args.all else name
            path = out / f"{stem}.wav"
            write_wav(path, pcm)
            print(f"{path}  {len(pcm) // 2} frames")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
