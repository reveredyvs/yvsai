"""The startup banner: sigil, wordmark, boot readout."""

from __future__ import annotations

import io
import os
import sys
import unittest
from unittest import mock
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from rich.console import Console  # noqa: E402

from yvsai.ui import render, theme  # noqa: E402

ROWS = [("gpu", "—"), ("cpu", "40°C")]

# The narrowest terminal the full art fits in.
WIDE = render._ART_W + 2


def paint(cols: int, skin: str = "fool") -> str:
    """Drive the real banner at a fixed width."""
    buf = io.StringIO()
    prev_console, prev_hook = render.console(), render._width_hook
    render._console = Console(file=buf, width=cols, force_terminal=False)
    render.set_width_hook(lambda: cols + 2)  # width() subtracts two
    try:
        render.banner(theme.get(skin), subtitle="1 local model(s)", rows=ROWS)
    finally:
        render._console = prev_console
        render.set_width_hook(prev_hook)
    return buf.getvalue()


class SigilArt(unittest.TestCase):
    def test_height_is_the_measured_floor_for_the_spiral(self):
        # Twenty rows, and the number is a TRADE rather than a floor.
        self.assertEqual(len(render._SIGIL), 20)

    def test_it_is_braille_not_half_blocks(self):
        # Half blocks give 1x2 dots per cell; braille gives 2x4.
        ink = {ch for row in render._SIGIL for ch in row if ch != " "}
        self.assertTrue(ink, "the sigil is blank")
        for ch in ink:
            self.assertTrue(
                0x2800 <= ord(ch) <= 0x28FF, f"{ch!r} is not a braille cell"
            )

    def test_every_row_fits_the_declared_width(self):
        # _SIGIL_W drives the readout's column; a row longer than it
        # would push that line's text out of alignment on that line
        # only.
        for row in render._SIGIL:
            self.assertLessEqual(len(row), render._SIGIL_W)

    def test_the_wordmark_reads_yvs_ai(self):
        # The hyphen is a glyph in the art, not punctuation in a
        # string, so nothing else in the tree spells the name this way.
        self.assertEqual(len(render._WORDMARK), 8)
        widths = {len(r) for r in render._WORDMARK}
        self.assertEqual(len(widths), 1, "wordmark rows are ragged")


class Gutters(unittest.TestCase):
    def test_the_wordmark_tucks_in_closer_than_the_readout(self):
        # The whole point of measuring twice.
        self.assertLess(render._WORD_GUTTER, render._ROWS_GUTTER)

    def test_each_gutter_clears_the_rows_it_actually_sits_beside(self):
        # A gutter narrower than its own rows would overprint the art.
        nw = len(render._WORDMARK)
        self.assertGreater(
            render._WORD_GUTTER, max(len(r) for r in render._SIGIL[:nw])
        )
        self.assertGreater(
            render._ROWS_GUTTER, max(len(r) for r in render._SIGIL)
        )


class Widths(unittest.TestCase):
    def test_wide_terminal_gets_the_sigil_beside_the_wordmark(self):
        out = paint(WIDE)
        self.assertIn("⣿", out)
        self.assertIn("███████╗", out)
        both = [ln for ln in out.splitlines() if "⣿" in ln and "██" in ln]
        self.assertTrue(both, "sigil and wordmark are not on a line")

    def test_the_readout_moves_up_beside_the_art(self):
        out = paint(WIDE)
        beside = [
            ln
            for ln in out.splitlines()
            if "gpu" in ln and any(0x2800 < ord(ch) <= 0x28FF for ch in ln)
        ]
        self.assertTrue(beside, "the readout is not beside the sigil")

    def test_narrow_terminal_drops_the_sigil_and_keeps_the_wordmark(self):
        # Wide enough for the wordmark but not the pair. Printing both
        # here is what makes a banner wrap.
        out = paint(render._WORD_W + 6)
        self.assertIn("███████╗", out)
        self.assertNotIn("⣿", out)

    def test_very_narrow_terminal_collapses_to_one_line(self):
        out = paint(render._WORD_W - 4)
        self.assertNotIn("⣿", out)
        self.assertNotIn("███████╗", out)
        self.assertIn("yvsai", out)

    def test_the_thresholds_are_derived_from_the_art_not_hardcoded(self):
        # Exactly wide enough, and one column short.
        need = render._ART_W + 2
        self.assertIn("⣿", paint(need))
        self.assertNotIn("⣿", paint(need - 1))


class LongValues(unittest.TestCase):
    """A verbose GPU name must not be able to shear the emblem."""

    LONG = "GTX 1070 with Max-Q Design · 4096 MiB · CUDA ✓ · driver 550.120"

    def paint_long(self, cols: int) -> str:
        buf = io.StringIO()
        prev_console, prev_hook = render.console(), render._width_hook
        render._console = Console(file=buf, width=cols, force_terminal=False)
        render.set_width_hook(lambda: cols + 2)
        try:
            render.banner(
                theme.get("fool"),
                subtitle="2 local model(s)",
                rows=[("gpu", self.LONG), ("cpu", "78°C")],
            )
        finally:
            render._console = prev_console
            render.set_width_hook(prev_hook)
        return buf.getvalue()

    def test_no_line_exceeds_the_terminal(self):
        for cols in (72, 84, 90, 100, 120):
            for ln in self.paint_long(cols).splitlines():
                self.assertLessEqual(
                    render._visible(ln), cols, f"line overran at {cols} cols"
                )

    def test_the_sigil_survives_a_long_value(self):
        out = self.paint_long(WIDE).splitlines()
        for row in render._SIGIL:
            if row.strip():
                self.assertTrue(
                    any(row.strip() in ln for ln in out),
                    f"sigil row missing or displaced: {row!r}",
                )

    def test_the_value_is_elided_not_wrapped(self):
        out = self.paint_long(WIDE)
        self.assertIn("…", out)
        self.assertNotIn("driver 550.120", out)


class Colour(unittest.TestCase):
    def test_the_sigil_is_brightest_at_the_eye(self):
        # The wordmark fades top-to-bottom.
        t = theme.get("fool")
        mid = len(render._SIGIL) // 2
        self.assertEqual(render._sigil_style(mid, t), t.accent)
        self.assertEqual(render._sigil_style(0, t), t.border)

    def test_it_recolours_with_the_skin(self):
        # One emblem, tinted from the active theme
        seen = {
            render._sigil_style(len(render._SIGIL) // 2, theme.get(n))
            for n in theme.SKINS
        }
        self.assertGreater(len(seen), 1)


if __name__ == "__main__":
    unittest.main()


class TheGeneratorStillDrawsWhatShips(unittest.TestCase):
    """Tools/make_sigil.py must reproduce _SIGIL exactly."""

    def test_it_matches_byte_for_byte(self):
        import importlib.util

        path = Path(__file__).resolve().parents[1] / "tools" / "make_sigil.py"
        spec = importlib.util.spec_from_file_location("make_sigil", path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)

        drawn = tuple(
            mod.braille(mod.sigil(mod.DOTS).coverage(), mod.THRESHOLD)
        )
        self.assertEqual(
            drawn,
            render._SIGIL,
            "tools/make_sigil.py no longer draws the shipped sigil",
        )


class Boxed(unittest.TestCase):
    """Four edges, and the right one has to land in the same column."""

    def test_every_line_is_the_same_width(self):
        # The same as each other, NOT the same as the terminal: the box
        # is sized to its content and stops there.
        for cols in (WIDE, WIDE + 7, WIDE + 40):
            with self.subTest(cols=cols):
                widths = {
                    render._visible(ln)
                    for ln in paint(cols).splitlines()
                    if ln.strip()
                }
                self.assertEqual(len(widths), 1, f"ragged box: {widths}")
                self.assertLessEqual(widths.pop(), cols)

    def test_a_wide_terminal_does_not_stretch_the_box(self):
        # The control for the above: "all the same width" is also true
        # of a box that fills every terminal it is given.
        narrow = render._visible(paint(WIDE + 5).splitlines()[0])
        wide = render._visible(paint(WIDE + 60).splitlines()[0])
        self.assertEqual(narrow, wide, "the box stretched with the terminal")

    def test_the_name_rides_the_top_rule(self):
        first = paint(WIDE).splitlines()[0]
        self.assertIn("yvsai", first)
        self.assertIn("━", first)

    def test_body_rows_carry_both_rails(self):
        from yvsai.ui import caps

        body = [ln for ln in paint(WIDE).splitlines() if "⣿" in ln]
        self.assertTrue(body)
        for ln in body:
            self.assertTrue(ln.startswith(caps.RAIL), repr(ln[:4]))
            self.assertTrue(ln.endswith(caps.RAIL), repr(ln[-4:]))

    def test_a_long_value_is_elided_inside_the_box(self):
        # The control: cropping must happen before the rail, never by
        # pushing it off the edge.
        out = LongValues().paint_long(WIDE)
        self.assertIn("…", out)
        widths = {render._visible(x) for x in out.splitlines() if x.strip()}
        self.assertEqual(len(widths), 1, f"ragged box: {widths}")
        self.assertLessEqual(widths.pop(), WIDE)


class TheFenceRow(unittest.TestCase):
    def test_the_hint_names_a_value_the_setting_accepts(self):
        import re

        from yvsai.core.params import ALL
        from yvsai.ui import banner

        class _App:
            settings = {"sandbox": "off"}

        line = banner.fence_line(_App())
        m = re.search(r"/set sandbox (\S+)", line)
        self.assertIsNotNone(m, line)
        self.assertIn(m.group(1), ALL["sandbox"].choices)


class TheKitRowSaysHowMemoryIsRecalled(unittest.TestCase):
    """The banner's own memory count says it instead."""

    def kit_row(self, svc, cols=140):  # the whole screen
        import io
        import re

        from rich.console import Console

        from yvsai.app import Repl

        class Index:
            @staticmethod
            def all():
                return [1, 2, 3]

        class Mem:
            index = Index()

        class Stub:
            t = theme.get("fool")
            settings = {"temperature": 0.7}
            models: list = []
            pages_mem = Mem()
            embeddings = svc
            model = None
            remote = None
            _scope = "s"
            _session_id = None
            _gpu_line = ""
            _booting = True

        buf = io.StringIO()
        prev_console, prev_hook = render.console(), render._width_hook
        render._console = Console(file=buf, width=cols, force_terminal=False)
        render.set_width_hook(lambda: cols + 2)
        try:
            Repl.paint_banner(Stub())
        finally:
            render._console = prev_console
            render.set_width_hook(prev_hook)
        return re.sub(r"\s+", " ", buf.getvalue())

    def test_by_meaning_when_the_embedder_is_on(self):
        class On:
            active = True

        out = self.kit_row(On())
        self.assertIn("3 memories", out)
        self.assertNotIn("words only", out)

    def test_words_only_when_it_is_off(self):
        class Off:
            active = False

        self.assertIn(
            "⚠ memory is recalled by words only", self.kit_row(Off())
        )

    def test_switched_off_by_the_setting_is_not_a_warning(self):
        class Chosen:
            active = False
            why_not = "off by setting"

        self.assertNotIn("words only", self.kit_row(Chosen()))


class TheModelRow(unittest.TestCase):
    def paint_with(self, model, remote, cols=120):
        import io

        from rich.console import Console

        from yvsai.app import Repl

        class Stub:
            t = theme.get("fool")
            settings = {"temperature": 0.7}
            models: list = []
            pages_mem = None
            _scope = "webshop"
            _session_id = None
            _gpu_line = "GTX 1070"
            _booting = True

        Stub.model, Stub.remote = model, remote
        buf = io.StringIO()
        prev_console, prev_hook = render.console(), render._width_hook
        render._console = Console(file=buf, width=cols, force_terminal=False)
        render.set_width_hook(lambda: cols + 2)
        try:
            Repl.paint_banner(Stub())
        finally:
            render._console = prev_console
            render.set_width_hook(prev_hook)
        return buf.getvalue()

    class _Remote:
        name = "Entrim"
        base_url = "https://api.entrim.ai/v1"
        model = "deepseek-ai/DeepSeek-V4-Flash"

    class _Local:
        name = "LFM2.5-2.6B-heretic-Q6_K"

    def test_a_hosted_model_is_named(self):
        out = self.paint_with(None, self._Remote())
        self.assertIn("deepseek-ai/DeepSeek-V4-Flash", out)
        self.assertNotIn("none loaded", out)

    def test_a_local_model_is_named_when_nothing_is_hosted(self):
        # The control. `go_local` clears `remote`, so a local model is
        # the one in force exactly when no endpoint is set.
        out = self.paint_with(self._Local(), None)
        self.assertIn("LFM2.5-2.6B-heretic-Q6_K", out)

    def test_a_hosted_model_wins_over_the_last_local_one(self):
        out = self.paint_with(self._Local(), self._Remote())
        self.assertIn("DeepSeek-V4-Flash", out)
        self.assertNotIn("LFM2.5-2.6B-heretic-Q6_K", out)

    def test_neither_still_says_so(self):
        # The other control: "never say no model" is the wrong fix.
        self.assertIn("no model", self.paint_with(None, None))

    def test_the_header_is_version_model_and_place(self):
        # Three rows beside the mark, and none of the old readout's
        # machine trivia on a hosted session.
        from yvsai import __version__

        out = self.paint_with(None, self._Remote())
        self.assertIn(f"yvsai {__version__}", out)
        self.assertIn("DeepSeek-V4-Flash", out)
        for gone in ("GPU", "HOST", "keyring", "READY", "PEERS", "temp"):
            with self.subTest(gone=gone):
                self.assertNotIn(gone, out)

    def test_a_local_model_names_its_gpu(self):
        out = self.paint_with(self._Local(), None)
        self.assertIn("GTX 1070", out)


class RepaintingInPlace(unittest.TestCase):
    """A skin change has to reach the emblem without reprinting it."""

    def build(self, cols=122):
        import re

        from yvsai.app import Repl
        from yvsai.ui.screen import Transcript

        class Remote:
            name = "Entrim"
            base_url = "https://x/v1"
            model = "deepseek/v4"

        class Stub:
            model = None
            remote = Remote()
            settings = {"temperature": 0.7, "banner": "full"}
            models: list = []
            pages_mem = None
            _scope = "s"
            _session_id = None
            _gpu_line = "GTX 1070"
            _booting = True
            paint_banner = Repl.paint_banner
            repaint_banner = Repl.repaint_banner

            def __init__(self):
                self.transcript = Transcript()
                self.t = theme.get("fool")

        app = Stub()
        prev_sink, prev_hook = render._sink, render._width_hook
        render.set_sink(app.transcript)
        render.set_width_hook(lambda: cols)
        env = mock.patch.dict(
            os.environ,
            {"COLORTERM": "truecolor", "TERM": "xterm-256color"},
        )
        env.start()
        self.addCleanup(env.stop)
        # NO_COLOR is checked for presence and BEFORE anything else, so
        # setting COLORTERM does not reach past it.
        os.environ.pop("NO_COLOR", None)
        prev_console, render._console = render._console, None
        self.addCleanup(setattr, render, "_console", prev_console)
        self.addCleanup(render.set_width_hook, prev_hook)
        self.addCleanup(render.set_sink, prev_sink)
        app.paint_banner()
        self.bare = lambda s: re.sub(r"\x1b\[[0-9;]*m", "", s)
        return app

    def test_the_span_stops_at_the_bottom_rule(self):
        app = self.build()
        start, end = app._banner_span
        self.assertTrue(app.transcript.lines[end - 1].strip())
        self.assertIn("⣿", "".join(app.transcript.lines[start:end]))

    def test_every_line_is_recoloured(self):
        app = self.build()
        start, end = app._banner_span
        before = list(app.transcript.lines[start:end])
        app.t = theme.get("verdigris")
        self.assertTrue(app.repaint_banner())
        after = app.transcript.lines[start:end]
        self.assertEqual(len(before), len(after))
        changed = sum(1 for a, b in zip(before, after, strict=True) if a != b)
        self.assertEqual(changed, len(before), "some rows kept the old skin")

    def test_the_art_itself_does_not_move(self):
        # The control.
        app = self.build()
        start, end = app._banner_span
        before = [self.bare(x) for x in app.transcript.lines[start:end]]
        app.t = theme.get("verdigris")
        app.repaint_banner()
        after = [self.bare(x) for x in app.transcript.lines[start:end]]
        # The ART COLUMN only.
        col = 2 + render._SIGIL_W  # past the rail and its space
        art_before = [x[:col] for x in before if "⣿" in x]
        self.assertTrue(art_before)
        self.assertEqual(art_before, [x[:col] for x in after if "⣿" in x])

    def test_the_top_rule_names_the_version(self):
        from yvsai import __version__

        app = self.build()
        start, _end = app._banner_span
        self.assertIn(
            f"yvsai {__version__}", self.bare(app.transcript.lines[start])
        )

    def test_it_bails_when_the_span_has_moved(self):
        # Trimming, /new, or anything else that shifts the buffer.
        app = self.build()
        app._banner_span = (3, 25)
        self.assertFalse(app.repaint_banner())

    def test_it_bails_with_no_span_at_all(self):
        app = self.build()
        del app._banner_span
        self.assertFalse(app.repaint_banner())
