"""The three chimes: the generator still draws them, and they still mean it."""

from __future__ import annotations

import array
import importlib.util
import math
import sys
import unittest
import wave
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.core import sound  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
GENERATOR = ROOT / "tools" / "make_sounds.py"

NOTES = {
    "C#3": 138.59,
    "C#5": 554.37,
    "E5": 659.26,
    "E#5": 698.46,
    "G#5": 830.61,
    "C#6": 1108.73,
    "F#6": 1479.98,
}


def generator():
    spec = importlib.util.spec_from_file_location("make_sounds", GENERATOR)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def samples(path: Path, t0: float = 0.0, t1: float = 9.9):
    with wave.open(str(path)) as w:
        rate = w.getframerate()
        a = array.array("h")
        a.frombytes(w.readframes(w.getnframes()))
    return list(a[int(t0 * rate) : int(t1 * rate)]), rate


def energy_at(block, rate: int, freq: float) -> float:
    """Goertzel: the magnitude at one frequency, Hann-windowed."""
    n = len(block)
    k = round(freq * n / rate)
    w = 2 * math.pi * k / n
    coeff = 2 * math.cos(w)
    s1 = s2 = 0.0
    for i, x in enumerate(block):
        x *= 0.5 - 0.5 * math.cos(2 * math.pi * i / n)
        s0 = x + coeff * s1 - s2
        s2, s1 = s1, s0
    return math.sqrt(max(0.0, s2 * s2 + s1 * s1 - coeff * s1 * s2)) / n


def spectrum(name: str, t0: float, t1: float) -> dict[str, float]:
    """Every named note's energy in one window, scaled to the loudest."""
    block, rate = samples(sound.sound_file(name), t0, t1)
    got = {n: energy_at(block, rate, f) for n, f in NOTES.items()}
    top = max(got.values()) or 1.0
    return {n: v / top for n, v in got.items()}


class TheGeneratorStillDrawsWhatShips(unittest.TestCase):
    def test_each_chime_is_reproduced(self):
        mod = generator()
        for name in sound.BUILTIN:
            with self.subTest(name):
                drawn = array.array("h")
                drawn.frombytes(mod.render("fog", name))
                shipped, _ = samples(sound.sound_file(name))
                self.assertEqual(
                    len(drawn),
                    len(shipped),
                    f"{name}.wav is a different length than the generator "
                    f"now draws",
                )
                worst = max(
                    abs(a - b) for a, b in zip(drawn, shipped, strict=True)
                )
                self.assertLessEqual(
                    worst,
                    1,
                    f"tools/make_sounds.py no longer draws {name}.wav "
                    f"(worst sample differs by {worst})",
                )


class TheHarmonyIsWhatTheDesignSays(unittest.TestCase):
    def test_the_gate_chime_has_no_third_in_it(self):
        got = spectrum("gate", 0.02, 0.32)
        self.assertGreater(got["G#5"], 0.5, "the fifth is not there")
        self.assertGreater(got["C#5"], 0.5, "the root is not there")
        for third in ("E5", "E#5"):
            self.assertLess(
                got[third],
                0.10,
                f"gate has grown a third ({third}) and is no longer bare",
            )

    def test_the_settle_chime_lands_major_not_minor(self):
        # The picardy third, and the assertion the whole sound exists
        # for.
        got = spectrum("settle", 0.40, 0.95)
        self.assertGreater(
            got["E#5"],
            0.5,
            "the raised third is gone — settle no longer resolves major",
        )
        self.assertLess(
            got["E5"],
            got["E#5"] / 10,
            "settle has a minor third in its landing chord",
        )
        self.assertGreater(got["G#5"], 0.2, "the fifth is not there")

    def test_the_query_chime_is_left_hanging_on_the_fourth(self):
        got = spectrum("query", 0.30, 0.80)
        self.assertEqual(
            max(got, key=lambda n: got[n]),
            "F#6",
            "query no longer ends on the suspension",
        )


if __name__ == "__main__":
    unittest.main()
