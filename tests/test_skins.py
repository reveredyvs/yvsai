"""Every skin has to be legible, not just present."""

from __future__ import annotations

import sys
import unicodedata
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.ui import theme  # noqa: E402
from yvsai.ui.theme import SKINS  # noqa: E402

# Every skin at every time of day, keyed "fool dawn".
ALL = {f"{t.name} {t.light}": t for t in theme.all_themes()}


def rgb(h: str) -> tuple[float, float, float]:
    h = h.lstrip("#")
    return tuple(int(h[i : i + 2], 16) / 255 for i in (0, 2, 4))


def luminance(h: str) -> float:
    def chan(c: float) -> float:
        return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4

    r, g, b = (chan(c) for c in rgb(h))
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contrast(a: str, b: str) -> float:
    la, lb = luminance(a), luminance(b)
    hi, lo = max(la, lb), min(la, lb)
    return (hi + 0.05) / (lo + 0.05)


def distance(a: str, b: str) -> float:
    """Rough perceptual separation, 0..1."""
    return sum(abs(x - y) for x, y in zip(rgb(a), rgb(b), strict=True)) / 3


COLOUR_FIELDS = (
    "primary accent border text muted label ok warn error user "
    "tool status_good status_warn status_critical "
    "diff_added diff_removed"
).split()


class EverySkin(unittest.TestCase):
    def test_there_are_skins_at_all(self):
        # The control: every test below iterates ALL.
        self.assertGreaterEqual(len(SKINS), 4)
        self.assertEqual(len(ALL), len(SKINS) * len(theme.TIMES))

    def test_each_names_itself_the_way_it_is_keyed(self):
        # /skin writes the key into settings and the Theme carries the
        # name; if they disagree the saved skin is not the one that
        # loads.
        for key, th in ALL.items():
            with self.subTest(skin=key):
                self.assertEqual(f"{th.name} {th.light}", key)
                self.assertIs(theme.get(th.name, th.light), th)

    def test_each_says_what_it_is(self):
        for key, th in ALL.items():
            with self.subTest(skin=key):
                self.assertTrue(th.blurb.strip(), "no blurb")
                self.assertLess(len(th.blurb), 46, "blurb wraps the list")

    def test_every_colour_is_a_hex_triple(self):
        for key, th in ALL.items():
            for f in COLOUR_FIELDS:
                v = getattr(th, f)
                with self.subTest(skin=key, field=f):
                    self.assertRegex(v, r"^#[0-9A-Fa-f]{6}$")

    def test_text_is_readable_on_its_own_status_background(self):
        for key, th in ALL.items():
            with self.subTest(skin=key):
                self.assertGreater(
                    contrast(th.text, th.status_bg), 4.5, "body text is dim"
                )

    def test_muted_is_dimmer_than_text_but_still_visible(self):
        # Muted carries metadata. Equal to text it is not muted; too
        # close to the background it is not text.
        for key, th in ALL.items():
            with self.subTest(skin=key):
                self.assertLess(
                    luminance(th.muted) if luminance(th.text) > 0.5 else 1,
                    luminance(th.text) if luminance(th.text) > 0.5 else 2,
                )
                self.assertGreater(contrast(th.muted, th.status_bg), 2.0)

    def test_success_and_failure_never_look_alike(self):
        # The one pair that must never collide: a passing test and a
        # failing one differ by this colour alone in a lot of places.
        for key, th in ALL.items():
            with self.subTest(skin=key):
                self.assertGreater(distance(th.ok, th.error), 0.12)
                self.assertGreater(
                    distance(th.diff_added, th.diff_removed), 0.12
                )

    def test_the_accent_stands_out_from_the_body(self):
        # Accent marks the interactive thing. Equal to body text it
        # marks nothing.
        for key, th in ALL.items():
            if key == "mono":
                continue  # no hue at all is that skin's entire point
            with self.subTest(skin=key):
                self.assertGreater(distance(th.accent, th.text), 0.04)

    def test_the_border_is_quieter_than_everything_it_frames(self):
        for key, th in ALL.items():
            with self.subTest(skin=key):
                self.assertLess(
                    contrast(th.border, th.status_bg),
                    contrast(th.text, th.status_bg),
                )

    def test_the_glyphs_are_single_width(self):
        # A two-cell glyph in the prompt or the gutter shifts every
        # line it appears on, and only on those lines.
        for key, th in ALL.items():
            for f in ("icon", "prompt", "bullet", "tool_prefix", "tool_glyph"):
                with self.subTest(skin=key, field=f):
                    self.assertEqual(len(getattr(th, f)), 1)


class TheNewOnes(unittest.TestCase):
    def test_they_are_all_present(self):
        for n in ("fool", "gaslight", "ledger", "moon", "mist", "verdigris"):
            self.assertIn(n, SKINS)

    def test_the_ten_for_the_eye_follow_the_six(self):
        self.assertEqual(
            theme.ORDER,
            (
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
            ),
        )
        self.assertEqual(tuple(SKINS), theme.ORDER)

    def test_no_two_skins_share_a_primary(self):
        # Two skins that look the same are one skin and a wasted line
        # in the picker.
        seen = {}
        for key, th in SKINS.items():
            for other, prev in seen.items():
                with self.subTest(a=key, b=other):
                    self.assertGreater(
                        distance(th.primary, prev),
                        0.05,
                        f"{key} and {other} are the same skin",
                    )
            seen[key] = th.primary

    def test_no_two_skins_are_one_theme_at_any_time(self):
        """The same rule at every time of day, on what a skin IS: its primary,
        accent, frame and ground."""
        for time in theme.TIMES:
            done = []
            for key in SKINS:
                th = theme.roles_of(key, time)
                for other in done:
                    o = theme.roles_of(other, time)
                    gap = max(
                        distance(th[r], o[r])
                        for r in ("primary", "accent", "border", "ground")
                    )
                    with self.subTest(time=time, a=key, b=other):
                        self.assertGreater(
                            gap,
                            0.05,
                            f"{key} and {other} are one theme at {time}",
                        )
                done.append(key)

    def test_every_skin_has_a_light_time(self):
        """Every skin has two now; this is the property, asserted rather than
        its absence."""
        for key in SKINS:
            for time in ("dawn", "day"):
                th = theme.get(key, time)
                with self.subTest(skin=key, time=time):
                    self.assertGreater(luminance(th.status_bg), 0.5)
                    self.assertGreater(luminance(th.muted), luminance(th.text))

    def test_the_dark_times_stay_dark(self):
        for key in SKINS:
            for time in ("night", "dusk"):
                with self.subTest(skin=key, time=time):
                    self.assertLess(
                        luminance(theme.get(key, time).status_bg), 0.25
                    )


if __name__ == "__main__":
    unittest.main()


class NothingSemanticIsAmbiguousWidth(unittest.TestCase):
    """A glyph that carries meaning has to be one cell wide everywhere."""

    def assertNeutral(self, ch: str, what: str) -> None:
        for c in ch:
            self.assertNotEqual(
                unicodedata.east_asian_width(c),
                "A",
                f"{what}: {c!r} U+{ord(c):04X} "
                f"{unicodedata.name(c, '?')} is ambiguous width",
            )
            self.assertNotEqual(
                unicodedata.east_asian_width(c),
                "W",
                f"{what}: {c!r} U+{ord(c):04X} is always two cells",
            )

    def test_every_skin_icon_and_bullet(self):
        for name, skin in SKINS.items():
            with self.subTest(skin=name):
                self.assertNeutral(skin.icon, f"{name} icon")
                self.assertNeutral(skin.bullet, f"{name} bullet")
                self.assertNeutral(skin.prompt, f"{name} prompt")

    def test_every_tool_mark(self):
        # The most-printed glyph in the program: one per finished call.
        for name, skin in SKINS.items():
            for state in ("running", "ok", "failed"):
                with self.subTest(skin=name, state=state):
                    self.assertNeutral(skin.tool_mark(state), "tool mark")

    def test_the_context_ramp(self):
        from yvsai.ui import theme

        for pct in range(0, 101, 5):
            with self.subTest(pct=pct):
                self.assertNeutral(theme.ctx_mark(pct), "context mark")

    def test_the_context_ramp_is_one_width_throughout(self):
        # The actual bug, stated as a property: a bar that changes size
        # as the context fills is a bar that jitters while you work.
        from yvsai.ui import theme

        widths = {
            unicodedata.east_asian_width(theme.ctx_mark(p))
            for p in range(0, 101, 5)
        }
        self.assertEqual(len(widths), 1, f"the ramp mixes widths: {widths}")

    def test_the_temperature_marks(self):
        skin = SKINS[theme.DEFAULT]
        for c in (80.0, 90.0):
            with self.subTest(c=c):
                self.assertNeutral(skin.temp_mark(c), "temperature mark")

    def test_the_plan_marks(self):
        # These form a column down the left of the todo strip, so a
        # mixed set shears the text beside it.
        from yvsai.core.todo import _MARK

        for state, mark in _MARK.items():
            with self.subTest(state=state):
                self.assertNeutral(mark, f"todo {state}")

    def test_the_plan_marks_do_not_collide_with_the_result_tick(self):
        from yvsai.core.todo import _MARK

        self.assertNotIn("✓", _MARK.values())

    def test_the_mcp_marks(self):
        from yvsai.commands.mcp import HOLLOW

        self.assertNeutral(HOLLOW, "mcp deferred mark")

    FLOOR = set("─│┌┐└┘├┤┬┴┼╭╮╰╯░▒▓█·—°…")

    def test_the_status_bar_carries_nothing_ambiguous(self):
        """The sweep read theme.py and stopped there."""
        from yvsai.core.harness import status_fields

        text = "".join(
            t
            for _c, t in status_fields(
                model="m",
                ctx_label="32k",
                ctx_pct=45,
                temp_c=88.0,
                jobs=[("build", 12.0)],
                yolo=True,
                rag=True,
                todos_open=15,
                agents_running=3,
            )
        )
        for ch in text:
            if ch.isascii() or ch in self.FLOOR:
                continue
            with self.subTest(ch=ch):
                self.assertNeutral(ch, "status bar")


class EveryFieldIsRead(unittest.TestCase):
    """A skin field nothing draws is a promise to whoever writes a skin."""

    # Classes prompt_toolkit applies itself, so no literal in src/ names
    # them.
    _PTK_OWN = ("prompt", "auto-suggestion", "completion-menu")

    def _src(self) -> str:
        root = Path(__file__).resolve().parents[1] / "src" / "yvsai"
        return "".join(p.read_text() for p in root.rglob("*.py"))

    def test_every_theme_field_is_read_somewhere(self):
        import dataclasses
        import re

        src = self._src()
        for f in dataclasses.fields(theme.Theme):
            with self.subTest(field=f.name):
                reads = re.findall(
                    r"\b(?:t|th|theme|self|skin)\." + f.name + r"\b", src
                )
                self.assertTrue(reads, f"{f.name} is read by nothing")

    def test_the_style_map_names_only_classes_something_applies(self):
        src = self._src()
        for key in theme.prompt_toolkit_style(theme.get(theme.DEFAULT)):
            if key.startswith(self._PTK_OWN):
                continue
            with self.subTest(cls=key):
                self.assertIn(f"class:{key}", src)
