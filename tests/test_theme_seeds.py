"""A theme file of seeds, fitted at every time of day."""

from __future__ import annotations

import dataclasses
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from yvsai.ui import colourmath as cm
from yvsai.ui import theme, themefit


def close(a: str, b: str) -> bool:
    ra = [round(c * 255) for c in cm.hex_rgb(a)]
    rb = [round(c * 255) for c in cm.hex_rgb(b)]
    return all(abs(x - y) <= 1 for x, y in zip(ra, rb, strict=True))


class _Folder(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(theme.set_user, {})

    def write(self, name: str, body) -> Path:
        p = self.dir / f"{name}.json"
        p.write_text(body if isinstance(body, str) else json.dumps(body))
        return p

    def load(self, name: str, body, extra=()):
        self.write(name, body)
        themes, problems = theme.load_user(self.dir, extra=list(extra))
        theme.set_user(themes)
        return themes, problems

    def assertIsBase(self, name: str, base: str) -> None:
        """`name` draws `base` at every time, glyphs and all, and carries no
        marks."""
        for time in theme.TIMES:
            th, want = theme.get(name, time), theme.get(base, time)
            with self.subTest(time=time):
                self.assertEqual((th.name, th.light), (name, time))
                for f in theme.COLOUR_FIELDS:
                    self.assertEqual(getattr(th, f), getattr(want, f), f)
                for g in ("icon", "prompt", "bullet", "tool_prefix"):
                    self.assertEqual(getattr(th, g), getattr(want, g))
                self.assertEqual(th.marks, {})


class AFileOfSeeds(_Folder):
    def test_it_is_fitted_at_every_time_of_day(self):
        _, problems = self.load(
            "kelp", {"base": "tidepool", "seeds": {"primary": "#7FB0E0"}}
        )
        self.assertEqual(problems, [])
        seeds = {**themefit.SKINS["tidepool"], "primary": "#7FB0E0"}
        for time in theme.TIMES:
            want = themefit.palette(
                "tidepool",
                time,
                seeds=seeds,
                shared=themefit.SHARED["tidepool"],
            )
            th = theme.get("kelp", time)
            with self.subTest(time=time):
                self.assertEqual((th.name, th.light), ("kelp", time))
                for role in ("primary", "text", "ground", "glass", "muted"):
                    self.assertEqual(
                        getattr(th, role if role != "glass" else "status_bg"),
                        want[role],
                        role,
                    )

    def test_its_light_times_are_light_and_its_dark_times_dark(self):
        self.load("kelp", {"base": "tidepool", "seeds": {"accent": "#C8A0D0"}})
        for time in ("night", "dusk"):
            self.assertLess(cm.luminance(theme.get("kelp", time).ground), 0.25)
        for time in ("dawn", "day"):
            self.assertGreater(
                cm.luminance(theme.get("kelp", time).ground), 0.5
            )

    def test_what_it_leaves_out_is_its_base(self):
        _, problems = self.load(
            "ice", {"base": "glacier", "glyphs": {"icon": "✦"}}
        )
        self.assertEqual(problems, [])
        for time in theme.TIMES:
            th, base = theme.get("ice", time), theme.get("glacier", time)
            with self.subTest(time=time):
                for f in theme.COLOUR_FIELDS:
                    self.assertTrue(close(getattr(th, f), getattr(base, f)), f)
                self.assertEqual(th.icon, "✦")
                self.assertEqual(th.prompt, base.prompt)
                self.assertEqual(th.tool_prefix, base.tool_prefix)

    def test_no_base_is_the_default_skin(self):
        self.load("plain", {"seeds": {}})
        self.assertTrue(
            close(
                theme.get("plain", "day").primary,
                theme.get("fool", "day").primary,
            )
        )

    def test_its_marks_are_kept_as_written(self):
        marks = {"ok": "✔", "failed": "✘", "not-a-mark": "⁂"}
        themes, problems = self.load("m", {"marks": marks})
        self.assertEqual(problems, [])
        for time in theme.TIMES:
            self.assertEqual(theme.get("m", time).marks, marks)

    def test_shared_draws_one_role_in_another(self):
        self.load(
            "one-ink",
            {"base": "moon", "seeds": {}, "shared": {"label": "primary"}},
        )
        for time in theme.TIMES:
            th = theme.get("one-ink", time)
            with self.subTest(time=time):
                self.assertEqual(th.label, th.primary)

    def test_a_seed_the_base_shares_away_is_still_drawn(self):
        # fool draws its warning in its gold (`SHARED`). A file that
        # seeds a warning of its own and says nothing of sharing wants
        # that warning.
        self.load("warm", {"base": "fool", "seeds": {"warn": "#D98841"}})
        for time in theme.TIMES:
            th = theme.get("warm", time)
            with self.subTest(time=time):
                self.assertNotEqual(th.warn, th.primary)
                self.assertEqual(th.label, th.accent)  # the rest still shared

    def test_a_copy_of_a_bases_seeds_is_the_base(self):
        """What `/skin new <name> from <skin>` is to write: every seed of the
        base, its glyphs and no marks."""
        for base in ("fool", "tidepool", "ledger", "gaslight"):
            body = {
                "base": base,
                "seeds": {k: themefit.SKINS[base][k] for k in themefit.SEEDS},
                "glyphs": dict(themefit.SKINS[base]["glyphs"]),
                "marks": {},
            }
            self.dir = Path(tempfile.mkdtemp())
            _, problems = self.load("copy", body)
            self.assertEqual(problems, [])
            for time in theme.TIMES:
                th, want = theme.get("copy", time), theme.get(base, time)
                with self.subTest(base=base, time=time):
                    for f in theme.COLOUR_FIELDS:
                        self.assertTrue(
                            close(getattr(th, f), getattr(want, f)), f
                        )

    def test_shared_given_is_the_whole_of_it(self):
        self.load("apart", {"base": "fool", "seeds": {}, "shared": {}})
        for time in theme.TIMES:
            th = theme.get("apart", time)
            with self.subTest(time=time):
                self.assertNotEqual(th.warn, th.primary)
                self.assertNotEqual(th.label, th.accent)

    def test_the_papers_ground_is_kept_only_while_the_ground_is_ledgers(self):
        self.load("ink", {"base": "ledger", "seeds": {"accent": "#B07A4A"}})
        self.assertEqual(theme.get("ink", "day").ground, "#EDE2C6")
        self.load("slate", {"base": "ledger", "seeds": {"ground": "#101418"}})
        self.assertNotEqual(theme.get("slate", "day").ground, "#EDE2C6")

    def test_hostile_seeds_are_fitted_to_the_same_floors(self):
        """The four meanings no look may merge get four hues; every one of them
        red is refused."""
        seeds = {r: "#FF0000" for r in themefit.SEEDS}
        seeds.update(ok="#00FF00", warn="#FFFF00", primary="#0000FF")
        seeds["ground"] = "#FFFFFF"
        _, problems = self.load("loud", {"seeds": seeds})
        self.assertEqual(problems, [])
        for time in theme.TIMES:
            th = theme.get("loud", time)
            with self.subTest(time=time):
                self.assertEqual(th.light, time)
                self.assertGreaterEqual(cm.contrast(th.text, th.ground), 9.0)
                self.assertGreaterEqual(cm.contrast(th.user, th.ground), 11.0)
                self.assertGreaterEqual(
                    cm.contrast(th.text, th.status_bg), 7.0
                )
                for role in ("primary", "accent", "ok", "warn", "error"):
                    self.assertGreaterEqual(
                        cm.contrast(getattr(th, role), th.ground), 4.5, role
                    )
                    self.assertGreaterEqual(
                        cm.contrast(getattr(th, role), th.status_bg), 4.0, role
                    )
                self.assertGreaterEqual(cm.contrast(th.muted, th.ground), 4.0)

    def test_a_shipped_glyph_the_base_draws_is_the_bases(self):
        base = theme.get("fool")
        glyphs = {
            "icon": base.icon,
            "prompt": base.prompt,
            "bullet": base.bullet,
            "tool_prefix": base.tool_prefix,
        }
        _, problems = self.load("same", {"glyphs": glyphs})
        self.assertEqual(problems, [])

    def test_it_is_found_by_name_and_answers_each_time(self):
        themes, _ = self.load("kelp", {"base": "tidepool", "seeds": {}})
        self.assertIn("kelp", theme.user_names())
        self.assertIs(theme.get("kelp"), themes["kelp"])
        self.assertIs(theme.get("kelp", "night"), themes["kelp"])
        self.assertIsNot(theme.get("kelp", "dawn"), themes["kelp"])

    def test_the_blurb_is_its_own(self):
        self.load("kelp", {"blurb": "kelp under cold water", "seeds": {}})
        for time in theme.TIMES:
            self.assertEqual(
                theme.get("kelp", time).blurb, "kelp under cold water"
            )

    def test_the_same_file_is_not_fitted_twice(self):
        # A four-time fit is about a third of a second, and the folder
        # is read at boot, at `/skin reload` and at every plugin
        # reload.
        body = {"base": "heather", "seeds": {"accent": "#C890A8"}}
        self.load("moor", body)
        with mock.patch.object(
            themefit, "palette", wraps=themefit.palette
        ) as fitting:
            self.load("moor", body)
        self.assertEqual(fitting.call_count, 0)


class TheOneTimeShapeIsAsItWas(_Folder):
    def test_it_is_its_one_time_whatever_is_asked(self):
        themes, problems = self.load(
            "dim", {"base": "moon", "light": "dusk", "colors": {}}
        )
        self.assertEqual(problems, [])
        for time in theme.TIMES:
            self.assertIs(theme.get("dim", time), themes["dim"])
        self.assertEqual(themes["dim"].light, "dusk")
        self.assertEqual(themes["dim"].marks, {})


class AFileOfSeedsThatCannotBeInForce(_Folder):
    def setUp(self):
        super().setUp()
        # A fit stood in for below must not stay in the memo for a test
        # that asks for the same recipe after this class.
        theme._fitted.cache_clear()
        self.addCleanup(theme._fitted.cache_clear)

    def refused(self, body, why, base="fool", name="bad"):
        _, problems = self.load(name, body)
        self.assertEqual(len(problems), 1, problems)
        self.assertIn(f"{name}.json", problems[0])
        self.assertIn(why, problems[0])
        self.assertIn(f"using {base}", problems[0])
        self.assertIsBase(name, base)
        return problems[0]

    def test_meanings_that_fit_to_one_colour(self):
        # The fitter holds floors, not meanings: seeds that make failed
        # look like passed, or like a warning or the highlighted
        # answer, fit to one colour.
        for a, b, colour in (
            ("ok", "error", "#C0504E"),
            ("warn", "error", "#C0504E"),
            ("primary", "error", "#C0504E"),
            ("ok", "warn", "#7FD0A0"),
        ):
            with self.subTest(pair=(a, b)):
                self.dir = Path(tempfile.mkdtemp())
                said = self.refused(
                    {"shared": {}, "seeds": {a: colour, b: colour}},
                    "one colour",
                )
                self.assertIn(a, said)
                self.assertIn(b, said)

    def test_a_meaning_may_wear_another_roles_colour_on_purpose(self):
        # Shared is the skin saying so (fool's warning is its gold); it
        # is a status drawn in a non-status colour, never two statuses.
        _, problems = self.load(
            "gold", {"shared": {"warn": "primary"}, "seeds": {}}
        )
        self.assertEqual(problems, [])

    def test_every_shipped_skin_keeps_its_meanings_apart(self):
        for skin in themefit.SKINS:
            with self.subTest(skin=skin):
                own = themefit.SKINS[skin]
                body = {
                    "base": skin,
                    "seeds": {k: own[k] for k in themefit.SEEDS},
                }
                self.dir = Path(tempfile.mkdtemp())
                _, problems = self.load("copy", body)
                self.assertEqual(problems, [])

    def test_a_seed_that_is_not_a_colour(self):
        self.refused(
            {"base": "lichen", "seeds": {"accent": "green"}},
            "accent",
            "lichen",
        )

    def test_a_seed_that_is_not_a_seed(self):
        self.refused({"seeds": {"sparkle": "#FFFFFF"}}, "sparkle")

    def test_seeds_that_are_not_an_object(self):
        self.refused({"seeds": ["#FFFFFF"]}, "seeds")

    def test_a_shared_role_that_is_not_one(self):
        self.refused({"seeds": {}, "shared": {"text": "primary"}}, "text")

    def test_a_shared_value_that_is_not_a_role(self):
        self.refused({"seeds": {}, "shared": {"warn": "#FF0000"}}, "warn")

    def test_glyphs_that_are_not_one(self):
        for glyph, why in (
            ("ab", "icon"),
            ("界", "icon"),  # two cells everywhere
            ("○", "icon"),  # ambiguous: two cells on a CJK terminal
            (" ", "icon"),
            ("\x1b", "icon"),
            ("​", "icon"),  # a zero-width format character
            (5, "icon"),
        ):
            with self.subTest(glyph=glyph):
                self.dir = Path(tempfile.mkdtemp())
                self.refused({"glyphs": {"icon": glyph}}, why)

    def test_a_glyph_slot_that_is_not_one(self):
        self.refused({"glyphs": {"eye": "◉"}}, "eye")

    def test_marks_that_are_not_names_to_glyphs(self):
        self.refused({"marks": ["✔"]}, "marks")
        self.dir = Path(tempfile.mkdtemp())
        self.refused({"marks": {"ok": 5}}, "marks")

    def test_the_one_time_shapes_keys_beside_seeds(self):
        # Two shapes in one file: colours set by hand at one time, and
        # seeds fitted at four. Neither half can be the file's meaning.
        self.refused({"seeds": {}, "colors": {"accent": "#A78AD5"}}, "colors")
        self.dir = Path(tempfile.mkdtemp())
        self.refused({"glyphs": {}, "light": "dawn"}, "light")

    def test_an_unknown_base(self):
        self.refused({"base": "neon", "seeds": {}}, "neon")

    def test_a_fit_that_raises(self):
        with mock.patch.object(themefit, "palette", side_effect=ValueError):
            self.refused(
                {"base": "fen", "seeds": {"accent": "#B0A0A0"}},
                "could not be fitted",
                "fen",
            )

    def test_a_fit_under_the_floors(self):
        def flat(skin, time, seeds=None, shared=None):
            p = dict(theme.roles_of("fool", time))
            p["text"] = p["ground"]
            return p

        with mock.patch.object(themefit, "palette", side_effect=flat):
            said = self.refused({"seeds": {"accent": "#A0B0C0"}}, "its text")
        self.assertIn("night", said)


class TheGlyphRule(unittest.TestCase):
    def test_one_neutral_printable_cell_is_a_glyph(self):
        for g in ("✦", "❯", "⧫", "▪", "≋", "x"):
            with self.subTest(g=g):
                self.assertIsNone(theme._glyph_problem(g))

    def test_a_markup_character_is_not_a_glyph(self):
        # The receipt and the no-screen picker write a skin's glyphs
        # into rich markup: [ opens a tag there and \ escapes the next
        # one.
        for g in ("[", "]", "\\"):
            with self.subTest(g=g):
                self.assertIn("markup", theme._glyph_problem(g) or "")

    def test_it_is_the_icons_rule(self):
        # One rule for a skin's four glyphs and its icon map, so the
        # two can never disagree about what draws as one cell.
        from yvsai.ui import caps

        for g in ("", "ab", "界", "○", " ", "\x1b", "​"):
            with self.subTest(g=g):
                self.assertIn(caps.glyph_problem(g), theme._glyph_problem(g))

    def test_every_other_shape_is_said(self):
        for g in ("", "ab", "界", "○", " ", "\t", "\x1b", "​", "́", 5):
            with self.subTest(g=g):
                said = theme._glyph_problem(g)
                self.assertIsInstance(said, str)
                self.assertTrue(said)


class TheThemeCarriesItsMarks(unittest.TestCase):
    def test_a_shipped_skin_has_none(self):
        for th in theme.all_themes():
            self.assertEqual(th.marks, {})
        self.assertNotIn("marks", theme.COLOUR_FIELDS)

    def test_a_theme_with_marks_is_still_a_key(self):
        """`roles.sentinel_theme` and `render.syntax_theme` are kept per theme
        in an lru_cache, so a Theme is hashed: a plain dict field would make
        every Theme unhashable."""
        from yvsai.ui import roles

        base = theme.get("fool")
        a = dataclasses.replace(base, marks={"ok": "✔"})
        b = dataclasses.replace(base, marks={"ok": "✓"})
        hash(a)
        self.assertNotEqual(a, b)
        self.assertEqual(roles.sentinel_theme(a).marks, {"ok": "✔"})
        self.assertEqual(roles.sentinel_theme(b).marks, {"ok": "✓"})


class APluginTheme(_Folder):
    def test_seeds_from_a_plugin_are_fitted_the_same_way(self):
        p = self.dir / "sea.json"
        p.write_text(json.dumps({"base": "tidepool", "seeds": {}}))
        themes, problems = theme.load_user(
            self.dir / "none", extra=[("plug:sea", p, "plug@market")]
        )
        theme.set_user(themes)
        self.assertEqual(problems, [])
        self.assertEqual(theme.get("plug:sea", "day").light, "day")

    def test_and_refused_in_the_plugins_words(self):
        p = self.dir / "sea.json"
        p.write_text(json.dumps({"seeds": {"accent": "teal"}}))
        _, problems = theme.load_user(
            self.dir / "none", extra=[("plug:sea", p, "plug@market")]
        )
        self.assertEqual(len(problems), 1)
        self.assertIn("plug:sea (plug@market)", problems[0])


class ThroughTheSkinCommand(_Folder):
    def setUp(self):
        super().setUp()
        from yvsai import commands
        from yvsai.ui import render

        commands.load()
        self.commands, self.render = commands, render
        prev = render._console
        self.addCleanup(setattr, render, "_console", prev)
        import yvsai.store.settings as store

        p = mock.patch.object(store, "save_settings", lambda s: None)
        p.start()
        self.addCleanup(p.stop)
        self.app = type("App", (), {})()
        self.app.theme = theme.get("fool")
        self.app.settings = {}
        self.app._light_seen = "night"
        type(self.app).t = property(lambda s: s.theme)

    def skin(self, arg):
        from rich.console import Console

        self.render._console = Console(
            file=io.StringIO(), width=120, force_terminal=False
        )
        self.commands.get("skin").handler(self.app, arg)

    def test_a_time_of_day_is_worn(self):
        self.load("kelp", {"base": "tidepool", "seeds": {}})
        self.skin("kelp dawn")
        self.assertIs(self.app.theme, theme.get("kelp", "dawn"))
        self.skin("day")
        self.assertIs(self.app.theme, theme.get("kelp", "day"))

    def test_reload_keeps_the_time_it_is_worn_at(self):
        self.write("kelp", {"base": "tidepool", "seeds": {}})
        with mock.patch("yvsai.paths.themes_dir", return_value=self.dir):
            self.skin("reload")
            self.skin("kelp dusk")
            self.skin("reload")
        self.assertEqual(
            (self.app.theme.name, self.app.theme.light), ("kelp", "dusk")
        )

    def test_the_picker_offers_each_time_and_keeps_the_one_picked(self):
        from yvsai.commands import system

        self.load("kelp", {"base": "tidepool", "seeds": {}})
        themes, rows, _ = system._skin_rows(self.app)
        mine = [(t.name, t.light) for t in themes if t.name == "kelp"]
        self.assertEqual(mine, [("kelp", t) for t in theme.TIMES])

        shown = {}
        self.app.screen = type(
            "Screen", (), {"show_aside": lambda s, *a, **k: shown.update(k)}
        )()
        self.skin("")
        at = themes.index(theme.get("kelp", "dawn"))
        shown["pick"](at)
        self.assertEqual(self.app.settings["light"], "dawn")
        self.assertIs(self.app.theme, theme.get("kelp", "dawn"))


if __name__ == "__main__":
    unittest.main()
