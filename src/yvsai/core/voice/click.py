"""The soft clicks at the start and the stop of a held space."""

from __future__ import annotations

import math
import os
import struct
import wave
from pathlib import Path

from yvsai import paths

RATE = 16000
LENGTH = 0.04
TONES = {"start": 1320.0, "stop": 880.0}
LOUD = 0.22


def path(kind: str) -> Path:
    """The click's file, made once."""
    if kind not in TONES:
        raise KeyError(kind)
    folder = paths.cache_dir() / "voice-clicks"
    p = folder / f"{kind}.wav"
    if p.is_file():
        return p
    folder.mkdir(parents=True, exist_ok=True)
    n = int(RATE * LENGTH)
    f = TONES[kind]
    frames = b"".join(
        struct.pack(
            "<h",
            int(
                32767
                * LOUD
                * math.exp(-t / (n / 5))
                * min(1.0, t / 24)
                * math.sin(2 * math.pi * f * t / RATE)
            ),
        )
        for t in range(n)
    )
    part = p.with_name(f".{p.name}.{os.getpid()}")
    with wave.open(str(part), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes(frames)
    os.replace(part, p)
    return p


def play(kind: str, player=None) -> None:
    """Play a click, or nothing: never raises."""
    try:
        p = path(kind)
    except (KeyError, OSError):
        return
    if player is None:
        from yvsai.core import sound

        player = sound.play
    try:
        player(p)
    except Exception:  # noqa: BLE001
        pass
