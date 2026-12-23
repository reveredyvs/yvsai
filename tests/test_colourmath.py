"""The arithmetic every theme is fitted with."""

from __future__ import annotations

import unittest

from yvsai.ui import colourmath as cm

SEEDS = ("#C9A227", "#9B7EC8", "#D8B45E", "#8FA8D8", "#A8A8C0", "#7FD4B4")


def close(a: str, b: str, step: int = 1) -> bool:
    ra = [round(c * 255) for c in cm.hex_rgb(a)]
    rb = [round(c * 255) for c in cm.hex_rgb(b)]
    return all(abs(x - y) <= step for x, y in zip(ra, rb, strict=True))


class TheMaths(unittest.TestCase):
    def test_contrast_runs_from_one_to_twenty_one(self):
        self.assertAlmostEqual(cm.contrast("#FFFFFF", "#000000"), 21.0, 2)
        self.assertAlmostEqual(cm.contrast("#777777", "#777777"), 1.0, 6)

    def test_hex_round_trips(self):
        self.assertEqual(cm.rgb_hex(cm.hex_rgb("#C9A227")), "#C9A227")

    def test_oklch_round_trips(self):
        for h in SEEDS:
            with self.subTest(h=h):
                self.assertTrue(close(cm.from_oklch(*cm.to_oklch(h)), h))

    def test_mix_ends_are_its_inputs(self):
        a, b = "#C9A227", "#12101C"
        self.assertTrue(close(cm.mix(a, b, 0.0), b))
        self.assertTrue(close(cm.mix(a, b, 1.0), a))

    def test_fit_clears_its_target_and_keeps_its_hue(self):
        ground = "#0F0D19"
        out = cm.fit("#6E6A78", ground, 4.0, True)
        self.assertGreaterEqual(cm.contrast(out, ground), 4.0)
        _, _, h0 = cm.to_oklch("#6E6A78")
        _, _, h1 = cm.to_oklch(out)
        self.assertLess(abs(h0 - h1), 0.05)

    def test_fit_moves_the_other_way_on_a_light_ground(self):
        ground = "#F3F2FC"
        out = cm.fit("#C9A227", ground, 4.5, False)
        self.assertGreaterEqual(cm.contrast(out, ground), 4.5)
        self.assertLess(cm.lightness(out), cm.lightness("#C9A227"))

    def test_lightness_spans_black_to_white(self):
        self.assertLess(cm.lightness("#000000"), 0.01)
        self.assertGreater(cm.lightness("#FFFFFF"), 0.99)


if __name__ == "__main__":
    unittest.main()


class TheAPCAContrast(unittest.TestCase):
    """APCA-W3 0.0.98G-4g, the second opinion the themes are held to."""

    def test_the_ends_of_the_range(self):
        self.assertAlmostEqual(cm.apca("#FFFFFF", "#000000"), -107.9, 1)
        self.assertAlmostEqual(cm.apca("#000000", "#FFFFFF"), 106.0, 1)

    def test_the_reference_pair(self):
        self.assertAlmostEqual(cm.apca("#888888", "#FFFFFF"), 63.1, 1)

    def test_order_matters_and_equal_is_nothing(self):
        # Text first, ground second: swapped is another polarity and
        # another number, which is why the argument order is the API.
        self.assertNotAlmostEqual(
            abs(cm.apca("#DCD6C8", "#302E3B")),
            abs(cm.apca("#302E3B", "#DCD6C8")),
            1,
        )
        self.assertEqual(cm.apca("#777777", "#777777"), 0.0)

    def test_it_is_not_the_wcag_curve(self):
        # The fool dusk body text: 10.7:1 by WCAG, Lc -86.9 by APCA.
        self.assertAlmostEqual(cm.apca("#ECE6D8", "#302E3B"), -86.9, 1)
