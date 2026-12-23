"""A skin fitted to the terminal's own background, or not at all."""

from __future__ import annotations

import functools
import unittest

from yvsai.ui import colourmath as cm
from yvsai.ui import termbg, themefit

from . import test_themes_generated as tg

# Real terminals' backgrounds, at every time of day `light_for` reads.
FITTED = {
    "aubergine": "#300A24",  # night
    "black": "#000000",  # night
    "vs code": "#1E1E1E",  # night
    "catppuccin mocha": "#1E1E2E",  # night
    "solarized dark": "#002B36",  # dusk
    "dracula": "#282A36",  # dusk
    "one dark": "#282C34",  # dusk
    "gruvbox dark": "#282828",  # dusk
    "light grey": "#D8D8D8",  # dawn
    "white": "#FFFFFF",  # day
    "solarized light": "#FDF6E3",  # day
    "gruvbox light": "#FBF1C7",  # day
}
# Where no skin holds, and each is painted on its own ground instead.
FALLS_BACK = {
    "mid grey": "#808080",
    "nord": "#2E3440",
    "silver": "#C0C0C0",
}


def _rgb(h: str) -> tuple[int, int, int]:
    return tuple(round(c * 255) for c in cm.hex_rgb(h))


@functools.cache
def fits() -> dict[str, dict]:
    """(background, skin) → {"times": {its time: the palette}}, in the shape
    `test_themes_generated` reads."""
    out = {}
    for name, bg in {**FITTED, **FALLS_BACK}.items():
        time = termbg.light_for(_rgb(bg))
        for skin in themefit.SKINS:
            p = themefit.palette(skin, time, ground=bg)
            out[f"{skin} on {name}"] = {"times": {time: p}}
    return out


def _held() -> dict[str, dict]:
    return {
        k: v
        for k, v in fits().items()
        if any(k.endswith(f" on {n}") for n in FITTED)
    }


class TheGroundIsTheTerminals(unittest.TestCase):
    def test_the_ground_is_the_reported_colour_verbatim(self):
        for name, bg in {**FITTED, **FALLS_BACK}.items():
            with self.subTest(bg=name):
                p = fits()[f"fool on {name}"]
                ((time, roles),) = p["times"].items()
                self.assertEqual(roles["ground"].upper(), bg.upper())

    def test_the_time_is_the_backgrounds_whatever_was_asked(self):
        # Asked for day on black, the fit is night's: a fixed ground
        # has one polarity, and day's dark text on black is unreadable.
        on_black = themefit.palette("fool", "day", ground="#000000")
        night = themefit.palette("fool", "night", ground="#000000")
        self.assertEqual(on_black, night)
        self.assertEqual(themefit.time_of("#000000"), "night")
        self.assertEqual(themefit.time_of("#FFFFFF"), "day")

    def test_the_rule_is_light_for(self):
        for bg in ("#000000", "#300A24", "#2B2F42", "#D9CBA8", "#FFFFFF"):
            with self.subTest(bg=bg):
                self.assertEqual(
                    themefit.time_of(bg), termbg.light_for(_rgb(bg))
                )

    def test_a_skin_keeps_its_accents(self):
        p = fits()["fool on aubergine"]["times"]["night"]
        for role in ("primary", "accent"):
            with self.subTest(role=role):
                seed_h = cm.to_oklch(themefit.SKINS["fool"][role])[2]
                got_h = cm.to_oklch(p[role])[2]
                self.assertLess(abs(got_h - seed_h), 0.1)

    def test_the_shipped_skins_are_fitted_as_they_were(self):
        from yvsai.ui import theme

        for time in themefit.TIMES:
            with self.subTest(time=time):
                got = themefit.palette("fool", time)
                ship = theme.roles_of("fool", time)
                for role, value in got.items():
                    self.assertTrue(tg.close(value, ship[role]), role)

    def test_on_black_the_card_stands_off(self):
        # A lift in lightness off L=0 is no lift at all (1.0:1): on
        # black the surfaces are lifted until they stand off as night's
        # do.
        p = fits()["fool on black"]["times"]["night"]
        self.assertGreaterEqual(cm.contrast(p["glass"], p["ground"]), 1.25)
        self.assertGreater(cm.contrast(p["panel"], p["ground"]), 1.05)


class WhatIsFittedAndWhatIsNot(unittest.TestCase):
    def test_every_skin_fits_the_real_terminals(self):
        for key, payload in _held().items():
            ((time, p),) = payload["times"].items()
            with self.subTest(fit=key):
                self.assertIsNone(themefit.shortfall(p, time))

    def test_every_time_of_day_has_a_terminal_that_fits(self):
        times = {themefit.time_of(bg) for bg in FITTED.values()}
        self.assertEqual(times, set(themefit.TIMES))

    def test_what_holds_no_skin_falls_back(self):
        for name in FALLS_BACK:
            for skin in themefit.SKINS:
                with self.subTest(bg=name, skin=skin):
                    payload = fits()[f"{skin} on {name}"]
                    ((time, p),) = payload["times"].items()
                    self.assertIsNotNone(themefit.shortfall(p, time))

    def test_nord_is_refused_for_its_ceiling_and_not_its_floors(self):
        # Most skins hold every floor on nord; what refuses them is the
        # user's line over dusk's comfort ceiling, where its floor
        # binds.
        p = fits()["fool on nord"]["times"]["dusk"]
        self.assertEqual(themefit.shortfall(p, "dusk"), "user is over Lc 90")
        self.assertGreaterEqual(cm.contrast(p["user"], p["ground"]), 11.0)

    def test_neither_polarity_could_hold_the_grey(self):
        g = FALLS_BACK["mid grey"]
        self.assertLess(cm.contrast("#000000", g), 9.0)
        self.assertLess(cm.contrast("#FFFFFF", g), 9.0)

    def test_a_shipped_theme_has_no_shortfall(self):
        from yvsai.ui import theme

        for skin in themefit.SKINS:
            for time in themefit.TIMES:
                with self.subTest(skin=skin, time=time):
                    roles = theme.roles_of(skin, time)
                    self.assertIsNone(themefit.shortfall(roles, time))


class _Fitted:
    """`test_themes_generated`'s checks, over the fitted palettes."""

    @classmethod
    def setUpClass(cls):
        cls.built = _held()

    def each(self, times=tg.TIMES):
        for skin, payload in self.built.items():
            for time, p in payload["times"].items():
                if time in times:
                    yield skin, time, p


class TheFloorsHold(_Fitted, tg.TheFloors):
    def test_the_paper_skin_keeps_its_paper(self):
        self.skipTest("ledger's paper is its own ground, not the terminal's")


class TheBandsHold(_Fitted, tg.TheComfortBands):
    def test_the_owners_skin_carries_four(self):
        for key, payload in self.built.items():
            if not key.startswith("fool on "):
                continue
            ((time, p),) = payload["times"].items()
            with self.subTest(fit=key):
                self.assertEqual(p["warn"], p["primary"])
                self.assertEqual(p["label"], p["accent"])
                self.assertEqual(len({p[r] for r in tg.MEANING}), 4)


if __name__ == "__main__":
    unittest.main()
