"""A colour on screen is a role, and the role is resolved at the last step."""

from __future__ import annotations

import unittest

from prompt_toolkit.styles import Attrs

from yvsai.ui import roles, theme


def attrs(color: str | None = None, bgcolor: str | None = None) -> Attrs:
    return Attrs(
        color=color,
        bgcolor=bgcolor,
        bold=None,
        underline=None,
        strike=None,
        italic=None,
        blink=None,
        reverse=None,
        hidden=None,
        dim=None,
    )


def bare(h: str) -> str:
    return h.lstrip("#").lower()


class TheMapping(unittest.TestCase):
    def setUp(self):
        self.fool = theme.get("fool", "night")
        self.day = theme.get("ledger", "day")
        self.rc = roles.RoleColours(self.fool)
        self.s = roles.sentinel_theme(self.fool)

    def test_a_sentinel_foreground_becomes_the_live_colour(self):
        out = self.rc.transform_attrs(attrs(color=bare(self.s.accent)))
        self.assertEqual(out.color, bare(self.fool.accent))

    def test_a_sentinel_background_becomes_the_live_colour(self):
        out = self.rc.transform_attrs(attrs(bgcolor=bare(self.s.status_bg)))
        self.assertEqual(out.bgcolor, bare(self.fool.status_bg))

    def test_a_switch_changes_what_the_same_sentinel_means(self):
        self.rc.set(self.day)
        out = self.rc.transform_attrs(attrs(color=bare(self.s.accent)))
        self.assertEqual(out.color, bare(self.day.accent))
        self.assertIs(self.rc.real, self.day)

    def test_anything_else_passes_through(self):
        for c in ("ansired", "c9a227", "", None):
            with self.subTest(c=c):
                out = self.rc.transform_attrs(attrs(color=c, bgcolor=c))
                self.assertEqual((out.color, out.bgcolor), (c, c))

    def test_every_switch_is_a_new_hash_even_to_the_same_theme(self):
        # prompt_toolkit keeps a cache of resolved styles and repaints
        # in full only when this changes
        seen = {self.rc.invalidation_hash()}
        for th in (self.day, self.day, self.fool):
            self.rc.set(th)
            h = self.rc.invalidation_hash()
            self.assertNotIn(h, seen)
            seen.add(h)

    def test_the_sentinel_theme_keeps_its_name_and_glyphs(self):
        self.assertEqual(self.s.name, self.fool.name)
        self.assertEqual(self.s.light, self.fool.light)
        self.assertEqual(self.s.icon, self.fool.icon)
        self.assertEqual(self.s.blurb, self.fool.blurb)

    def test_every_colour_field_is_a_distinct_sentinel(self):
        values = [getattr(self.s, f) for f in theme.COLOUR_FIELDS]
        self.assertEqual(len(set(values)), len(values))
        for v in values:
            self.assertRegex(v, r"^#0102[0-9a-f]{2}$")

    def test_two_skins_have_the_same_sentinels(self):
        a, b = roles.sentinel_theme(self.fool), roles.sentinel_theme(self.day)
        for f in theme.COLOUR_FIELDS:
            self.assertEqual(getattr(a, f), getattr(b, f))

    def test_no_shipped_colour_is_a_sentinel(self):
        # A real colour equal to a sentinel would be remapped to a
        # role.
        for th in theme.all_themes():
            for f in theme.COLOUR_FIELDS:
                with self.subTest(theme=f"{th.name} {th.light}", field=f):
                    self.assertFalse(roles.is_sentinel(getattr(th, f)))


if __name__ == "__main__":
    unittest.main()
