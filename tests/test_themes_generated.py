"""The 64 themes are generated, and the artefact must match its generator."""

from __future__ import annotations

import importlib.util
import json
import unittest
from pathlib import Path

from yvsai.ui import colourmath as cm

ROOT = Path(__file__).resolve().parents[1]
GENERATOR = ROOT / "tools" / "make_themes.py"
SHIPPED = ROOT / "src" / "yvsai" / "data" / "themes"

SKINS = (
    "fool",
    "gaslight",
    "ledger",
    "moon",
    "mist",
    "verdigris",
    "tidepool",
    "glacier",
    "porcelain",
    "heather",
    "hearth",
    "bone",
    "lichen",
    "mulberry",
    "fen",
    "clay",
)
TIMES = ("night", "dusk", "dawn", "day")


def generator():
    spec = importlib.util.spec_from_file_location("make_themes", GENERATOR)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def close(a: str, b: str) -> bool:
    ra = [round(c * 255) for c in cm.hex_rgb(a)]
    rb = [round(c * 255) for c in cm.hex_rgb(b)]
    return all(abs(x - y) <= 1 for x, y in zip(ra, rb, strict=True))


class TheArtefactMatchesItsGenerator(unittest.TestCase):
    def test_every_skin_has_its_file(self):
        for skin in SKINS:
            with self.subTest(skin=skin):
                self.assertTrue((SHIPPED / f"{skin}.json").is_file())

    def test_every_colour_is_reproduced(self):
        built = generator().build()
        self.assertEqual(sorted(built), sorted(SKINS))
        for skin, payload in built.items():
            shipped = json.loads((SHIPPED / f"{skin}.json").read_text())
            self.assertEqual(shipped["glyphs"], payload["glyphs"])
            self.assertEqual(shipped["blurb"], payload["blurb"])
            self.assertEqual(sorted(shipped["times"]), sorted(TIMES))
            for time in TIMES:
                want = payload["times"][time]
                got = shipped["times"][time]
                self.assertEqual(sorted(got), sorted(want), (skin, time))
                for role, hex_ in want.items():
                    with self.subTest(skin=skin, time=time, role=role):
                        self.assertTrue(
                            close(got[role], hex_),
                            f"tools/make_themes.py no longer draws "
                            f"{skin} {time} {role}: shipped {got[role]}, "
                            f"generated {hex_}. Run the generator.",
                        )


class TheFitterIsInThePackage(unittest.TestCase):
    def test_the_generator_fits_with_the_packages_fitter(self):
        from yvsai.ui import themefit

        mod = generator()
        self.assertIs(mod.build, themefit.build)
        self.assertIs(mod.palette, themefit.palette)

    def test_the_fitter_reads_no_shipped_file(self):
        # `theme` reads every file `ORDER` names at import, and the
        # generator has to run before a new skin's file exists.
        import subprocess
        import sys

        out = subprocess.run(
            [
                sys.executable,
                "-c",
                "import sys, yvsai.ui.themefit; "
                "print('yvsai.ui.theme' in sys.modules)",
            ],
            capture_output=True,
            text=True,
            timeout=60,
        )
        self.assertEqual(out.stdout.strip(), "False", out.stderr)


class TheFloors(unittest.TestCase):
    """Every pair the screen draws one on another, read off the file."""

    @classmethod
    def setUpClass(cls):
        cls.built = generator().build()

    def each(self):
        for skin, payload in self.built.items():
            for time, p in payload["times"].items():
                yield skin, time, p

    def floor(self, fg: str, bg: str, ratio: float) -> None:
        for skin, time, p in self.each():
            with self.subTest(skin=skin, time=time, pair=f"{fg} on {bg}"):
                got = cm.contrast(p[fg], p[bg])
                self.assertGreaterEqual(
                    got, ratio, f"{skin} {time}: {fg} on {bg} is {got:.2f}"
                )

    def test_text_on_the_ground(self):
        self.floor("text", "ground", 9.0)

    def test_what_the_person_typed_on_the_ground(self):
        for skin, time, p in self.each():
            want = 12.0 if time in ("dawn", "day") else 11.0
            with self.subTest(skin=skin, time=time):
                self.assertGreaterEqual(
                    cm.contrast(p["user"], p["ground"]), want
                )

    def test_every_role_on_the_ground(self):
        for role in ("primary", "accent", "label", "ok", "warn", "error"):
            self.floor(role, "ground", 4.5)

    def test_muted_on_the_ground(self):
        self.floor("muted", "ground", 4.0)

    def test_text_on_every_tint(self):
        for tint in ("hit", "sel", "add_word", "del_word", "add_bg", "del_bg"):
            self.floor("text", tint, 4.5)

    def test_the_hit_the_find_bar_is_on(self):
        self.floor("user", "hit_now", 4.5)
        for skin, time, p in self.each():
            with self.subTest(skin=skin, time=time):
                self.assertGreaterEqual(
                    cm.contrast(p["hit_now"], p["hit"]), 1.25
                )

    def test_a_changed_line_reads_in_every_colour_drawn_on_it(self):
        """A diff row is code in the syntax roles, its file line number in
        muted and its own `−` or `+` mark, all on the line's tint."""
        syn = ("syn_kw", "syn_str", "syn_fn", "syn_num", "syn_type")
        for line, word, mark in (
            ("add_bg", "add_word", "ok"),
            ("del_bg", "del_word", "error"),
        ):
            self.floor("text", line, 7.0)
            self.floor("muted", line, 3.0)
            self.floor(mark, line, 3.5)
            self.floor("syn_comment", line, 3.0)
            for role in syn:
                self.floor(role, line, 3.5)
            self.floor("text", word, 5.0)
            for role in syn:
                self.floor(role, word, 3.0)

    def test_a_changed_line_is_seen_on_its_ground(self):
        """The tint is a tint: thinned for its floors, but never so far that it
        is the ground, and the word tint never the line's."""
        for line, word in (("add_bg", "add_word"), ("del_bg", "del_word")):
            for skin, time, p in self.each():
                with self.subTest(skin=skin, time=time, tint=line):
                    self.assertGreaterEqual(
                        cm.contrast(p[line], p["ground"]), 1.1
                    )
                    self.assertGreaterEqual(cm.contrast(p[word], p[line]), 1.1)

    def test_text_and_its_marks_on_glass(self):
        # The approval and question cards sit on glass: the command,
        # the agent's name and the five answers are text and roles on
        # it.
        self.floor("text", "glass", 7.0)
        for role in ("primary", "accent", "ok", "warn", "error"):
            self.floor(role, "glass", 4.0)
        self.floor("muted", "glass", 3.5)

    def test_the_highlighted_answer(self):
        # `appr.sel` draws the glass colour ON the primary: the one
        # pair where the role is the ground.
        self.floor("glass", "primary", 4.5)

    def test_the_picked_row(self):
        self.floor("accent", "sel", 3.0)
        self.floor("text", "panel", 7.0)
        self.floor("muted", "panel", 3.5)

    def test_night_and_dusk_are_dark_and_dawn_and_day_light(self):
        for skin, time, p in self.each():
            with self.subTest(skin=skin, time=time):
                if time in ("night", "dusk"):
                    self.assertLess(cm.luminance(p["ground"]), 0.25)
                else:
                    self.assertGreater(cm.luminance(p["ground"]), 0.5)

    def test_on_a_light_ground_muted_is_lighter_than_text(self):
        # parchment's lesson, the property and not its absence:
        # "dimmer" means nearer the ground, which on paper is lighter.
        for skin, time, p in self.each():
            if time not in ("dawn", "day"):
                continue
            with self.subTest(skin=skin, time=time):
                self.assertGreater(
                    cm.luminance(p["muted"]), cm.luminance(p["text"])
                )

    def test_the_paper_skin_keeps_its_paper(self):
        p = self.built["ledger"]["times"]
        self.assertEqual(p["day"]["ground"], "#EDE2C6")
        self.assertEqual(p["dawn"]["ground"], "#D9CBA8")


DARK = ("night", "dusk")
MEANING = ("primary", "accent", "label", "ok", "warn", "error")
STATUS = ("ok", "warn", "error")


def de(a: str, b: str) -> float:
    """Distance in OKLab, where about 0.02 is a just-noticeable step."""
    import math

    (La, Ca, Ha), (Lb, Cb, Hb) = cm.to_oklch(a), cm.to_oklch(b)
    pa = (La, Ca * math.cos(Ha), Ca * math.sin(Ha))
    pb = (Lb, Cb * math.cos(Hb), Cb * math.sin(Hb))
    return math.dist(pa, pb)


class TheComfortBands(unittest.TestCase):
    """The floors say what can be read; these say what can be read for an hour."""

    @classmethod
    def setUpClass(cls):
        cls.built = generator().build()

    def each(self, times=TIMES):
        for skin, payload in self.built.items():
            for time in times:
                yield skin, time, payload["times"][time]

    def band(self, role, lo=None, hi=None, times=TIMES):
        for skin, time, p in self.each(times):
            lc = abs(cm.apca(p[role], p["ground"]))
            with self.subTest(skin=skin, time=time, role=role):
                if lo is not None:
                    self.assertGreaterEqual(lc, lo, f"{skin} {time}")
                if hi is not None:
                    self.assertLessEqual(lc, hi, f"{skin} {time}")

    def test_body_text_after_dark_is_not_glare(self):
        # The editor themes' default text sits at Lc 56 to 82, Nord's
        # ports and Catppuccin at 80; Material's 87% white at 87.
        self.band("text", hi=85, times=DARK)

    def test_body_text_after_dark_is_not_thin(self):
        self.band("text", lo=80, times=DARK)

    def test_body_text_clears_the_body_minimum(self):
        # Dawn's text read Lc 73.8, under APCA's body minimum.
        self.band("text", lo=75)

    def test_his_line_after_dark_stays_under_the_maximum(self):
        # Lc 94.6 at night; the proposed dark-mode maximum is 90 for
        # body-size text, and the line is not bold any more.
        self.band("user", hi=90, times=DARK)

    def test_a_role_reads_as_text(self):
        # Every role is drawn as words: inline code, a heading, a table
        # header, a ✓ line.
        for role in MEANING:
            self.band(role, lo=50)

    def test_a_role_is_never_louder_than_the_prose(self):
        for role in MEANING:
            self.band(role, hi=70, times=DARK)

    def test_muted_is_read_and_not_disabled(self):
        self.band("muted", lo=45)

    def test_coloured_text_after_dark_keeps_inside_the_soft_envelope(self):
        """Saturated colour on a dark ground vibrates and reads brighter than
        its luminance (Material's dark-theme rule; the Helmholtz–Kohlrausch
        effect)."""
        for skin, time, p in self.each(DARK):
            for role in MEANING:
                L, C, _ = cm.to_oklch(p[role])
                cap = 0.13 if L <= 0.80 else 0.13 - 0.04 * (L - 0.80) / 0.15
                with self.subTest(skin=skin, time=time, role=role):
                    self.assertLessEqual(C, max(cap, 0.09) + 0.004)

    def test_a_status_is_another_roles_colour_or_clearly_its_own(self):
        """Between the two is two meanings in one colour by accident: fool's
        gold primary and amber warn were 0.037 apart, nine degrees of hue."""
        for skin, time, p in self.each():
            for a in STATUS:
                for b in MEANING:
                    if a == b:
                        continue
                    d = de(p[a], p[b])
                    with self.subTest(skin=skin, time=time, pair=f"{a}/{b}"):
                        self.assertTrue(d < 0.02 or d >= 0.06, f"{d:.3f}")

    def test_no_more_than_five_hues_carry_meaning(self):
        for skin, time, p in self.each():
            hues = {p[r] for r in MEANING if cm.to_oklch(p[r])[1] >= 0.04}
            with self.subTest(skin=skin, time=time):
                self.assertLessEqual(len(hues), 5, sorted(hues))

    def test_code_keeps_its_own_colours(self):
        """`SHARED` is for meanings in prose."""
        for skin, time, p in self.each():
            with self.subTest(skin=skin, time=time):
                self.assertNotEqual(p["syn_str"], p["syn_kw"])
                self.assertNotEqual(p["syn_str"], p["syn_type"])
                self.assertNotEqual(p["syn_kw"], p["syn_type"])

    def test_the_owners_skin_carries_four(self):
        for time in TIMES:
            p = self.built["fool"]["times"][time]
            with self.subTest(time=time):
                self.assertEqual(p["warn"], p["primary"])
                self.assertEqual(p["label"], p["accent"])
                self.assertEqual(len({p[r] for r in MEANING}), 4)

    def test_the_card_still_stands_off_its_ground(self):
        for skin, time, p in self.each(DARK):
            with self.subTest(skin=skin, time=time):
                self.assertGreaterEqual(
                    cm.contrast(p["glass"], p["ground"]), 1.25
                )


if __name__ == "__main__":
    unittest.main()
