from __future__ import annotations

import io
import re
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

TONES = ("note", "ok", "gap", "stop")


class EachToneLooksDifferent(unittest.TestCase):
    def draw(self, tone: str) -> str:
        from yvsai.ui import render, theme

        buf = io.StringIO()
        self.addCleanup(render.set_sink, render._sink)
        render.set_sink(buf)
        render.loop_check("a verdict", theme.get(theme.DEFAULT), tone)
        return re.sub(r"\x1b\[[0-9;]*m", "", buf.getvalue())

    def test_the_marks_differ(self):
        marks = {t: self.draw(t).strip()[:1] for t in TONES}
        self.assertEqual(
            len(set(marks.values())),
            len(marks),
            f"tones that read alike with colour off: {marks}",
        )

    def test_the_text_survives_in_every_tone(self):
        # The control.
        for tone in TONES:
            with self.subTest(tone=tone):
                self.assertIn("a verdict", self.draw(tone))

    def test_an_unknown_tone_still_draws(self):
        # This is a render path. A KeyError here costs the whole turn,
        # which is why the lookup settles rather than raising.
        self.assertIn("a verdict", self.draw("something-new"))


if __name__ == "__main__":
    unittest.main()
