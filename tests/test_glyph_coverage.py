"""Every glyph that carries meaning, against a common fallback font."""

from __future__ import annotations

import subprocess
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

FALLBACK = "DejaVu Sans Mono"

# Present in the fallback, and shipping. Each one's appearance depends on the
# reader having another font installed with it.
KNOWN_MISSING = {
    # In the status bar, all four predating this check.
    "⏵": "background jobs",
    "⬦": "running agents, and gaslight's icon",
    # The whole ⠄⠆⠖⠶⠿ context ramp is braille, and so is the turn spinner.
    "⠄": "the context ramp",
    "⠆": "the context ramp",
    "⠖": "the context ramp",
    "⠶": "the context ramp",
    "⠿": "the context ramp",
    "⠋": "the turn spinner",
    "⠙": "the turn spinner",
    "⠹": "the turn spinner",
    "⠸": "the turn spinner",
    "⠼": "the turn spinner",
    "⠴": "the turn spinner",
    "⠦": "the turn spinner",
    "⠧": "the turn spinner",
    "⠇": "the turn spinner",
    "⠏": "the turn spinner",
    # Skin identity and one result marker.
    "⤷": "the result glyph",
    "⬩": "ledger's bullet",
    "⬢": "verdigris's icon",
    # The /loop checker's voice, and the advisor sharing it.
    "⟐": "the checker and the advisor: a second model's opinion",
    "⟢": "the checker's 'confirmed' tone",
}


def _font():
    try:
        out = subprocess.run(
            ["fc-match", "-f", "%{file}", FALLBACK],
            capture_output=True,
            text=True,
            timeout=10,
        ).stdout.strip()
    except Exception:  # noqa: BLE001
        return None
    return out or None


def _semantic_glyphs() -> dict[str, str]:
    """Every mark that says something, and what it says."""
    from yvsai.ui import caps, fog, render, theme

    out: dict[str, str] = {}
    for name, th in theme.SKINS.items():
        for f in (
            "icon",
            "prompt",
            "bullet",
            "tool_prefix",
            "tool_glyph",
            "result_glyph",
            "eye",
        ):
            for ch in str(getattr(th, f, "")):
                out.setdefault(ch, f"{name}.{f}")
        for ch in th.spinner_frames:
            out.setdefault(ch, f"{name}.spinner_frames")
        for c in (0, 50, 100):
            out.setdefault(theme.ctx_mark(c), "the context ramp")
        for c in (70.0, 80.0, 90.0):
            for ch in th.temp_mark(c):
                out.setdefault(ch, "the heat mark")
    for ch in render._TICK:
        out.setdefault(ch, "the running tick")
    for ch in fog.GUTTER.strip():
        out.setdefault(ch, "the fog gutter")
    for ch in caps.CAPS:
        out.setdefault(ch, "the slate's caps")
    for ch, what in {
        "⧫": "a finished tool call",
        "✗": "a failed one",
        "✓": "a success",
        "▎": "the answer bar",
        "⋯": "there is more behind this row",
        "⟐": "the checker and the advisor",
        "⟢": "the checker: confirmed",
        "⟠": "the checker: not yet",
        "⊘": "the checker: stopped",
        "⌂": "the project scope",
        "⏵": "background jobs",
        "⬦": "running agents",
    }.items():
        out.setdefault(ch, what)
    return out


class EveryMarkIsDrawable(unittest.TestCase):
    def setUp(self):
        path = _font()
        if not path:
            self.skipTest(f"{FALLBACK} is not installed; nothing to measure")
        # Pillow is what measures the font, and it is no dependency of
        # the program or of `.[dev]`
        try:
            from PIL import ImageFont
        except ImportError:
            self.skipTest("Pillow is not installed; nothing to measure with")

        self.ft = ImageFont.truetype(path, 30)
        # What this font draws for a codepoint it does not have.
        # Comparing against it is the only way to tell "drawn" from
        # "drawn as .notdef".
        self.notdef = self.ft.getmask("￾").getbbox()

    def missing(self, ch: str) -> bool:
        try:
            return self.ft.getmask(ch).getbbox() == self.notdef
        except Exception:  # noqa: BLE001
            return True

    def test_no_new_glyph_is_missing_from_the_fallback(self):
        found = {
            ch: what
            for ch, what in _semantic_glyphs().items()
            if self.missing(ch) and ch not in KNOWN_MISSING
        }
        self.assertEqual(
            found,
            {},
            "these carry meaning and are not in "
            f"{FALLBACK}, so they depend on font fallback:\n"
            + "\n".join(
                f"  {c}  U+{ord(c):04X}  {w}" for c, w in found.items()
            )
            + "\n\nEither pick a glyph the fallback has, or add it to "
            "KNOWN_MISSING with the reason.",
        )

    def test_the_known_missing_list_is_still_accurate(self):
        # A list of exceptions that have quietly become wrong is worse
        # than no list: it reads as "we checked" while checking
        # nothing.
        stale = [c for c in KNOWN_MISSING if not self.missing(c)]
        self.assertEqual(
            stale,
            [],
            f"{stale} are in {FALLBACK} now — drop them from KNOWN_MISSING",
        )

    def test_the_check_can_actually_fail(self):
        # The control. If notdef detection breaks, every glyph reads as
        # present and this file silently stops testing anything.
        self.assertTrue(
            self.missing("\u0378"),
            "notdef detection is broken; this test proves nothing",
        )


class EveryMarkIsOneCell(unittest.TestCase):
    """A two-cell mark shifts every line it appears on, and only those."""

    def test_no_semantic_glyph_is_two_cells(self):
        from rich.cells import cell_len

        wide = {
            ch: w for ch, w in _semantic_glyphs().items() if cell_len(ch) != 1
        }
        self.assertEqual(wide, {})


if __name__ == "__main__":
    unittest.main()
