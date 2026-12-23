"""A presented picture is drawn in the transcript, in block-element cells."""

from __future__ import annotations

import os
import re
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from prompt_toolkit.application import create_app_session
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output import DummyOutput

from yvsai.core import pngread
from yvsai.ui import caps, picture, render, theme
from yvsai.ui.screen import Transcript

_ANSI = re.compile(r"\x1b\[[0-9;]*m")
TRUE = {"COLORTERM": "truecolor", "TERM": "xterm-256color"}


def plain(s: str) -> str:
    return _ANSI.sub("", s)


def png(w: int, h: int, rgb: bytes) -> bytes:
    from yvsai.core.screen import x11

    return x11.png(w, h, rgb)


def stripes(w: int, h: int) -> bytes:
    """Red rows over blue rows, alternating, so upper and lower differ."""
    out = bytearray()
    for y in range(h):
        out += (bytes((255, 0, 0)) if y % 2 == 0 else bytes((0, 0, 255))) * w
    return bytes(out)


class TheRows(unittest.TestCase):
    """The half-block tier: a cell is two pixels, one above the other."""

    def test_upper_pixel_is_the_foreground_lower_the_background(self):
        px = pngread.Pixels(1, 2, bytes((255, 0, 0, 0, 0, 255)))
        (row,) = picture.rows(px, 80, tier="halves")
        self.assertIn("38;2;255;0;0", row)
        self.assertIn("48;2;0;0;255", row)
        self.assertIn("▀", row)

    def test_every_row_is_as_wide_in_cells_as_the_picture(self):
        px = pngread.thumbnail(png(64, 36, stripes(64, 36)), 240, 36)
        out = picture.rows(px, 100, tier="halves")
        self.assertEqual(len(out), 18)
        widths = {render.visible_len(r) for r in out}
        self.assertEqual(widths, {len(picture.INDENT) + 64})

    def test_every_row_ends_at_the_default_state(self):
        # `_bake` cuts the prefix only where the ANSI state is default.
        px = pngread.thumbnail(png(8, 6, stripes(8, 6)), 240, 36)
        for r in picture.rows(px, 80, tier="halves"):
            self.assertTrue(r.endswith(render.RESET), repr(r[-12:]))

    def test_a_run_of_one_colour_is_one_escape(self):
        px = pngread.Pixels(40, 2, bytes((9, 9, 9)) * 80)
        (row,) = picture.rows(px, 80, tier="halves")
        self.assertEqual(len(_ANSI.findall(row)), 2, row)  # colour, reset

    def test_an_odd_last_row_lets_the_ground_through_below(self):
        px = pngread.Pixels(1, 3, bytes((255, 0, 0)) * 3)
        out = picture.rows(px, 80, tier="halves")
        self.assertEqual(len(out), 2)
        self.assertNotIn("48;2", out[1])  # no background of its own
        self.assertIn("▀", out[1])

    def test_a_pixel_that_is_a_role_sentinel_is_nudged(self):
        # #0102NN is how the screen spells a role: a pixel that colour
        # would be recoloured to the theme's field NN on every frame.
        px = pngread.Pixels(1, 2, bytes((1, 2, 5, 1, 2, 9)))
        (row,) = picture.rows(px, 80, tier="halves")
        self.assertNotIn(";1;2;5", row)
        self.assertNotIn(";1;2;9", row)
        self.assertIn("38;2;1;3;5", row)
        self.assertIn("48;2;1;3;9", row)

    def test_transparency_draws_nothing_there(self):
        # Upper shown and lower not: ▀ over the default background.
        # Upper not and lower shown: ▄. Neither: a bare space.
        px = pngread.Pixels(
            3, 2, bytes((200, 0, 0)) * 6, alpha=bytes((1, 0, 0, 0, 1, 0))
        )
        (row,) = picture.rows(px, 80, tier="halves")
        cells = plain(row)[len(picture.INDENT) :]
        self.assertEqual(cells, "▀▄ ")

    def test_a_narrow_window_shrinks_the_picture_to_fit(self):
        px = pngread.thumbnail(png(200, 20, stripes(200, 20)), 240, 36)
        for cols in (100, 60, 40):
            with self.subTest(cols=cols):
                out = picture.rows(px, cols, tier="halves")
                for r in out:
                    self.assertLessEqual(render.visible_len(r), cols)
                self.assertEqual(
                    len({render.visible_len(r) for r in out}), 1, out
                )


def sub(cells: list[tuple[int, int, int]]) -> bytes:
    return b"".join(bytes(c) for c in cells)


RED, BLUE = (255, 0, 0), (0, 0, 255)


class TheGlyphTier(unittest.TestCase):
    def test_vscode_draws_sextants(self):
        # Read in VS Code 1.136.1's bundle: `terminal.integrated
        # .customGlyphs` defaults on and covers U+1FB00-U+1FBFF.
        self.assertEqual(
            picture.glyphs({"TERM_PROGRAM": "vscode"}), "sextants"
        )

    def test_anything_else_draws_quadrants(self):
        for env in ({}, {"TERM": "xterm-256color"}, {"TERM_PROGRAM": "tmux"}):
            with self.subTest(env=env):
                self.assertEqual(picture.glyphs(env), "quadrants")

    def test_asking_wins_either_way(self):
        for asked in ("sextants", "quadrants", "halves"):
            with self.subTest(asked=asked):
                env = {"TERM_PROGRAM": "vscode", picture.ASK: asked}
                self.assertEqual(picture.glyphs(env), asked)
                self.assertEqual(picture.glyphs({picture.ASK: asked}), asked)

    def test_a_word_it_does_not_know_is_not_obeyed(self):
        env = {"TERM_PROGRAM": "vscode", picture.ASK: "sixel"}
        self.assertEqual(picture.glyphs(env), "sextants")


class EveryGlyphIsOneCell(unittest.TestCase):
    """A glyph two cells wide shifts every row it is in, and a picture is every
    row."""

    def test_every_glyph_of_every_tier(self):
        from prompt_toolkit.utils import get_cwidth
        from rich.cells import cell_len

        for tier in picture.TIERS:
            for ch in picture.GLYPHS[tier]:
                with self.subTest(tier=tier, glyph=f"U+{ord(ch):04X}"):
                    self.assertEqual(get_cwidth(ch), 1)
                    self.assertEqual(cell_len(ch), 1)
                    self.assertEqual(render.visible_len(ch), 1)

    def test_the_sextants_are_the_ones_unicode_names(self):
        import unicodedata

        table = picture.GLYPHS["sextants"]
        self.assertEqual(len(table), 64)
        for m, ch in enumerate(table):
            if m in (0, 21, 42, 63):
                continue  # space, ▌, ▐, █: the four Unicode left out
            places = "".join(str(i + 1) for i in range(6) if m >> i & 1)
            self.assertEqual(
                unicodedata.name(ch), f"BLOCK SEXTANT-{places}", m
            )
        self.assertEqual(
            (table[0], table[21], table[42], table[63]), (" ", "▌", "▐", "█")
        )

    def test_the_quadrants_are_in_the_fallback_font(self):
        # What a terminal that does not draw them itself needs of a
        # font.
        import subprocess

        try:
            path = subprocess.run(
                ["fc-match", "-f", "%{file}", "DejaVu Sans Mono"],
                capture_output=True,
                text=True,
                timeout=10,
            ).stdout.strip()
            from PIL import ImageFont
        except Exception:  # noqa: BLE001
            self.skipTest("no fontconfig or Pillow here")
        if not path:
            self.skipTest("DejaVu Sans Mono is not installed")
        ft = ImageFont.truetype(path, 30)
        notdef = ft.getmask("\u0378").getbbox()
        for ch in picture.GLYPHS["quadrants"].strip():
            self.assertNotEqual(ft.getmask(ch).getbbox(), notdef, ch)


class ASextantCell(unittest.TestCase):
    """Two by three pixels a cell, two colours: the split that leaves the least
    error, drawn as the sextant of the pixels in the first."""

    def cell(self, cells) -> str:
        px = pngread.Pixels(2, 3, sub(cells))
        (row,) = picture.rows(px, 80, tier="sextants")
        return row

    def test_one_corner_is_its_own_glyph_in_its_own_colour(self):
        row = self.cell([RED, BLUE, BLUE, BLUE, BLUE, BLUE])
        cells = plain(row)[len(picture.INDENT) :]
        self.assertEqual(cells, "\U0001fb00")  # BLOCK SEXTANT-1
        self.assertIn("38;2;255;0;0", row)
        self.assertIn("48;2;0;0;255", row)

    def test_a_left_half_is_the_half_block(self):
        row = self.cell([RED, BLUE, RED, BLUE, RED, BLUE])
        self.assertIn(plain(row).strip(), ("▌", "▐"))

    def test_one_colour_is_one_cell_of_it(self):
        row = self.cell([RED] * 6)
        self.assertIn("255;0;0", row)
        self.assertEqual(len(_ANSI.findall(row)), 2, row)

    def test_every_row_is_as_wide_as_its_cells(self):
        px = pngread.Pixels(20, 9, sub([RED, BLUE] * 90))
        out = picture.rows(px, 80, tier="sextants")
        self.assertEqual(len(out), 3)
        self.assertEqual(
            {render.visible_len(r) for r in out}, {len(picture.INDENT) + 10}
        )
        for r in out:
            self.assertTrue(r.endswith(render.RESET))

    def test_hidden_pixels_let_the_ground_through(self):
        px = pngread.Pixels(
            2, 3, sub([RED] * 6), alpha=bytes((1, 0, 1, 0, 1, 0))
        )
        (row,) = picture.rows(px, 80, tier="sextants")
        self.assertEqual(plain(row).strip(), "▌")
        self.assertNotIn("48;2", row)

    def test_a_role_sentinel_pixel_is_nudged(self):
        px = pngread.Pixels(2, 3, sub([(1, 2, 5)] * 3 + [(1, 2, 9)] * 3))
        (row,) = picture.rows(px, 80, tier="sextants")
        self.assertNotIn(";1;2;5", row)
        self.assertNotIn(";1;2;9", row)


class AStrokeOverNothing(unittest.TestCase):
    """A chart saved with a transparent ground is only its strokes, and a
    narrower window draws it from boxes of its kept pixels."""

    def picture(self) -> pngread.Pixels:
        rgb = bytearray(60 * 6 * 3)
        alpha = bytearray(60 * 6)
        for y in range(6):
            i = y * 60 + 31
            rgb[3 * i : 3 * i + 3] = bytes((255, 0, 0))
            alpha[i] = 1
        return pngread.Pixels(60, 6, bytes(rgb), bytes(alpha))

    def test_drawn_smaller_the_stroke_stays(self):
        # 60 pixels into 10 quadrant cells: a box is three pixels wide
        # and the stroke one of them.
        (row,) = picture.rows(self.picture(), 14, tier="quadrants", flat=True)
        self.assertIn("255;0;0", row)

    def test_a_photographs_rule_is_left_as_it_was(self):
        (row,) = picture.rows(self.picture(), 14, tier="quadrants")
        self.assertNotIn("255;0;0", row)


class AQuadrantCell(unittest.TestCase):
    def test_one_corner_is_its_own_glyph(self):
        px = pngread.Pixels(2, 2, sub([BLUE, BLUE, BLUE, RED]))
        (row,) = picture.rows(px, 80, tier="quadrants")
        self.assertIn(plain(row).strip(), ("▗", "▛"))
        self.assertIn("255;0;0", row)
        self.assertIn("0;0;255", row)

    def test_a_run_of_one_split_is_one_escape(self):
        px = pngread.Pixels(40, 2, sub([RED, BLUE] * 40))
        (row,) = picture.rows(px, 80, tier="quadrants")
        self.assertEqual(len(_ANSI.findall(row)), 2, row)


FIXTURES = Path(__file__).parent / "fixtures" / "pictures"


def fixture(name: str) -> bytes:
    return (FIXTURES / name).read_bytes()


def smooth_gradient(w: int, h: int) -> bytes:
    out = bytearray()
    for y in range(h):
        for x in range(w):
            out += bytes((x * 255 // w, y * 255 // h, 160))
    return png(w, h, bytes(out))


class FlatOrPhoto(unittest.TestCase):
    """A picture of a few flat colours with hard edges is drawn with its
    strokes picked out (`ink`); anything else is a photograph and drawn by the
    mean."""

    def verdict(self, data: bytes) -> bool:
        return picture.flat(picture.looks(pngread.decode(data), "sextants"))

    def test_charts_and_a_screenshot_are_flat(self):
        for name in ("chart.png", "chart-clear.png", "screenshot.png"):
            with self.subTest(name=name):
                self.assertTrue(self.verdict(fixture(name)))

    def test_a_photograph_is_not(self):
        self.assertFalse(self.verdict(fixture("photo.png")))

    def test_a_gradient_is_not(self):
        # Every neighbour a small step from the next: smooth, and drawn
        # by the mean, which is exact for it.
        self.assertFalse(self.verdict(smooth_gradient(640, 400)))
        self.assertFalse(self.verdict(smooth_gradient(48, 16)))

    def test_noise_is_not(self):
        # Nearly every step is hard, which a chart's are too; but
        # almost no two neighbours are the same colour, and a chart's
        # are.
        import random

        rnd = random.Random(3)
        data = png(200, 100, bytes(rnd.randrange(256) for _ in range(60000)))
        self.assertFalse(self.verdict(data))

    def test_one_colour_is_flat_and_too_little_to_judge_is_not(self):
        self.assertTrue(
            picture.flat(pngread.Pixels(20, 20, bytes((9, 9, 9)) * 400))
        )
        self.assertFalse(picture.flat(pngread.Pixels(1, 1, bytes(3))))


class TheGrid(unittest.TestCase):
    """What a picture is kept as: A1's footprint at the tier's grain, so a
    sextant picture is no larger on screen than a half-block one, only finer.
    """

    def test_a_chart_fills_the_rows(self):
        self.assertEqual(picture.grid(1200, 800, "halves"), (72, 48))
        self.assertEqual(picture.grid(1200, 800, "quadrants"), (144, 48))
        self.assertEqual(picture.grid(1200, 800, "sextants"), (144, 72))

    def test_a_wide_picture_fills_the_width(self):
        self.assertEqual(picture.grid(3200, 400, "sextants"), (320, 30))

    def test_a_small_picture_keeps_its_own_footprint(self):
        # 48x16 is 48 cells by 8 rows in half-blocks, and in each tier.
        for tier, want in (
            ("halves", (48, 16)),
            ("quadrants", (96, 16)),
            ("sextants", (96, 24)),
        ):
            with self.subTest(tier=tier):
                self.assertEqual(picture.grid(48, 16, tier), want)

    def test_twenty_four_rows_at_most(self):
        self.assertEqual(picture.THUMB_ROWS, 24)
        for tier, (sx, sy) in picture.TIERS.items():
            w, h = picture.grid(800, 8000, tier)
            with self.subTest(tier=tier):
                self.assertEqual(-(-h // sy), 24)
                self.assertLessEqual(w // sx, picture.THUMB_W)


class _Screen(unittest.TestCase):
    """A transcript and the render sink, the way the screen wires them."""

    cols = 100

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        pipe = self.enterContext(create_pipe_input())
        self.enterContext(create_app_session(input=pipe, output=DummyOutput()))
        self.t = theme.get(theme.DEFAULT)
        self.tr = Transcript()
        prev = (render._width_hook, render._sink, render._transcript)
        self.addCleanup(render.set_transcript, prev[2])
        self.addCleanup(render.set_sink, prev[1])
        self.addCleanup(render.set_width_hook, prev[0])
        render.set_width_hook(lambda: self.cols + 2)
        render.set_sink(self.tr)
        render.set_transcript(self.tr)
        render.end_batch()
        self.addCleanup(render.end_batch)
        render._prev_group = None
        self.env = self.enterContext(mock.patch.dict(os.environ, TRUE))
        os.environ.pop("NO_COLOR", None)
        # Pinned, since `patch.dict` adds keys and never takes one
        # away: a TERM_PROGRAM from the terminal running the suite
        # would pick the tier otherwise.
        os.environ.pop("TERM_PROGRAM", None)
        os.environ[picture.ASK] = "quadrants"
        self.enterContext(mock.patch.object(picture, "_lines", lambda: 40))

    def make(self, name: str, data: bytes) -> str:
        p = self.dir / name
        p.write_bytes(data)
        return str(p)

    def present(self, path: str, wait: bool = True):
        from yvsai.tools.present import PresentFile

        tool = PresentFile()
        result = tool.run(path=path)
        view = tool.view({"path": path}, result)
        render.tool_start("Present", path, self.t)
        render.tool_block(
            "Present",
            path,
            result,
            self.t,
            ok=True,
            header_printed=True,
            view=view,
        )
        if wait:
            self.assertTrue(picture.settle(10))

    def look(self, path: str, window: str = "calculator"):
        view = {
            "kind": "file",
            "path": path,
            "label": "PNG",
            "size": os.path.getsize(path),
            "dims": (64, 36),
        }
        render.tool_start("Look", window, self.t)
        render.tool_block(
            "Look",
            window,
            "ok",
            self.t,
            ok=True,
            header_printed=True,
            view=view,
        )
        self.assertTrue(picture.settle(10))

    def resize(self, cols: int, wait: bool = True) -> None:
        self.cols = cols
        self.tr.rebake(
            render.width(),
            lambda row, w: render.rebake_row(row, self.t, w),
            lambda src, w, kind: render.rebake_body(src, self.t, w, kind),
        )
        if wait:
            self.assertTrue(picture.settle(10))

    def pictures(self):
        return [b for b in self.tr.blocks.values() if b.kind == "picture"]

    def screen_text(self) -> list[str]:
        out: list[str] = []
        for i, ln in enumerate(self.tr.lines):
            b = self.tr.blocks.get(i)
            out.extend(plain(b.render() if b else ln).split("\n"))
        return out


class APresentedPicture(_Screen):
    def test_it_is_drawn_open_under_its_row(self):
        p = self.make("chart.png", png(64, 36, stripes(64, 36)))
        self.present(p)
        (blk,) = self.pictures()
        self.assertFalse(blk.collapsed)
        self.assertEqual(len(blk.lines), 18)  # 36 pixels down, two a row
        text = "\n".join(self.screen_text())
        self.assertIn("Present", text)
        self.assertIn("▀", text)

    def test_the_cap_names_the_tool_the_file_and_its_size(self):
        p = self.make("chart.png", png(64, 36, stripes(64, 36)))
        self.present(p)
        (blk,) = self.pictures()
        head = plain(blk.header())
        for word in ("present", "picture", "chart.png", "64×36"):
            self.assertIn(word, head)
        self.assertTrue(head.lstrip().startswith(caps.CAPS[0]))

    def test_the_cap_is_as_wide_as_the_picture(self):
        p = self.make("chart.png", png(64, 36, stripes(64, 36)))
        self.present(p)
        (blk,) = self.pictures()
        self.assertEqual(
            render.visible_len(blk.header()), render.visible_len(blk.lines[0])
        )

    def test_every_row_measures_its_width(self):
        p = self.make("chart.png", png(90, 50, stripes(90, 50)))
        self.present(p)
        (blk,) = self.pictures()
        for row in [blk.summary, *blk.lines]:
            self.assertLessEqual(render.visible_len(row), self.cols)
            self.assertEqual(render.visible_len(row), len(plain(row)))

    def test_a_click_on_the_picture_opens_the_file(self):
        p = self.make("chart.png", png(64, 36, stripes(64, 36)))
        self.present(p)
        (blk,) = self.pictures()
        for i in range(len(blk.lines)):
            self.assertEqual(blk.targets.get(i), p)

    def test_the_tool_row_keeps_its_own_block_and_target(self):
        p = self.make("chart.png", png(64, 36, stripes(64, 36)))
        self.present(p)
        calls = [b for b in self.tr.blocks.values() if b.kind == "call"]
        self.assertEqual(len(calls), 1)
        self.assertIn(p, set(calls[0].targets.values()))

    def test_only_the_newest_stays_open(self):
        # An open picture in the tail is parsed on every frame, so the
        # last one folds as the next arrives.
        a = self.make("a.png", png(64, 36, stripes(64, 36)))
        b = self.make("b.png", png(64, 36, stripes(64, 36)))
        self.present(a)
        self.present(b)
        first, second = self.pictures()
        self.assertTrue(first.collapsed)
        self.assertFalse(second.collapsed)

    def test_one_opened_by_hand_stays_open(self):
        a = self.make("a.png", png(64, 36, stripes(64, 36)))
        b = self.make("b.png", png(64, 36, stripes(64, 36)))
        self.present(a)
        (first,) = self.pictures()
        self.tr.toggle(first)  # closed by hand
        self.tr.toggle(first)  # and opened again
        self.present(b)
        self.assertFalse(self.pictures()[0].collapsed)

    def test_folded_it_says_there_is_more(self):
        a = self.make("a.png", png(64, 36, stripes(64, 36)))
        self.present(a)
        (blk,) = self.pictures()
        self.assertNotIn("⋯", plain(blk.header()))
        blk.collapsed = True
        self.assertIn("⋯", plain(blk.header()))

    def test_a_file_that_is_not_a_picture_draws_nothing(self):
        p = self.make("notes.txt", b"hello\n")
        self.present(p)
        self.assertEqual(self.pictures(), [])
        self.assertNotIn("picture", "\n".join(self.screen_text()))


class ThePictureIsDrawnOffTheTurn(_Screen):
    """Reading, sampling and drawing a picture is a few hundred milliseconds of
    Python, and nothing that slow may sit in front of the screen's thread,
    which has to notice Esc inside 50 ms, or a turn."""

    def hold(self, name: str):
        """Hold the worker inside `picture.<name>` until released."""
        go = threading.Event()
        real = getattr(picture, name)

        def held(*a, **k):
            go.wait(10)
            return real(*a, **k)

        self.enterContext(mock.patch.object(picture, name, held))
        self.addCleanup(go.set)
        return go

    def test_the_block_is_up_before_the_picture_is_drawn(self):
        go = self.hold("_decode")
        p = self.make("chart.png", png(64, 36, stripes(64, 36)))
        self.present(p, wait=False)
        (blk,) = self.pictures()
        self.assertFalse(blk.collapsed)
        self.assertEqual(len(blk.lines), 1)
        self.assertIn("drawing", plain(blk.lines[0]))
        self.assertEqual(blk.targets.get(0), p)
        go.set()
        self.assertTrue(picture.settle(10))
        self.assertEqual(len(blk.lines), 18)
        self.assertIn("▀", plain(blk.lines[0]))

    def test_nothing_is_decoded_or_drawn_on_the_callers_thread(self):
        # The test's thread stands for both callers: the turn's, which
        # shows a picture, and the screen's, which redraws it on a
        # resize.
        here = threading.current_thread()
        seen = []

        def spy(owner, name):
            real = getattr(owner, name)

            def call(*a, **k):
                seen.append((name, threading.current_thread()))
                return real(*a, **k)

            self.enterContext(mock.patch.object(owner, name, call))

        spy(pngread.Decoded, "sample")
        spy(picture, "_scaled")
        spy(picture, "_emit")
        p = self.make("wide.png", png(200, 30, stripes(200, 30)))
        self.present(p)
        self.resize(60)
        names = {n for n, _t in seen}
        self.assertEqual(names, {"sample", "_scaled", "_emit"})
        self.assertNotIn(here, {t for _n, t in seen})

    def test_a_resize_keeps_the_old_rows_cropped_until_the_new_ones(self):
        p = self.make("wide.png", png(200, 30, stripes(200, 30)))
        self.present(p)
        (blk,) = self.pictures()
        self.assertEqual(len(blk.lines), 7)
        go = self.hold("_emit")
        self.resize(60, wait=False)
        self.assertEqual(len(blk.lines), 7)
        for row in blk.lines:
            self.assertLessEqual(render.visible_len(row), 60)
            self.assertTrue(row.endswith(render.RESET))
        go.set()
        self.assertTrue(picture.settle(10))
        self.assertEqual(len(blk.lines), 4)
        for row in blk.lines:
            self.assertLessEqual(render.visible_len(row), 60)

    def test_a_late_drawing_for_an_old_width_is_not_put_up(self):
        # The window moves at the last moment: after the worker has
        # drawn for 100 columns and checked, before its rows go up.
        posts = []
        real = Transcript.redraw_block

        def racing(tr, block, lines, still):
            if not posts:
                self.resize(60, wait=False)
            done = real(tr, block, lines, still)
            posts.append((done, max(render.visible_len(r) for r in lines)))
            return done

        self.enterContext(
            mock.patch.object(Transcript, "redraw_block", racing)
        )
        p = self.make("wide.png", png(200, 30, stripes(200, 30)))
        self.present(p)
        self.assertEqual(posts[0], (False, 98))
        self.assertTrue(all(width <= 60 for done, width in posts if done))
        (blk,) = self.pictures()
        self.assertEqual(len(blk.lines), 4)

    def test_a_drawing_for_a_block_that_has_gone_is_dropped(self):
        go = self.hold("_decode")
        p = self.make("chart.png", png(64, 36, stripes(64, 36)))
        self.present(p, wait=False)
        self.tr.clear()
        go.set()
        self.assertTrue(picture.settle(10))
        self.assertEqual(self.pictures(), [])
        self.assertNotIn("▀", "\n".join(self.screen_text()))

    def test_a_picture_whose_block_has_gone_is_never_read(self):
        # `/new` with pictures still waiting their turn: none is read
        # for a block nobody will see.
        waiting, read = [], []
        real_kick, real_decode = picture._kick, picture._decode
        self.enterContext(
            mock.patch.object(
                picture, "_kick", lambda pic: waiting.append(pic)
            )
        )
        self.enterContext(
            mock.patch.object(
                picture,
                "_decode",
                lambda pic: read.append(pic) or real_decode(pic),
            )
        )
        p = self.make("chart.png", png(64, 36, stripes(64, 36)))
        self.present(p, wait=False)
        self.tr.clear()
        for pic in waiting:
            real_kick(pic)
        self.assertTrue(picture.settle(10))
        self.assertEqual(len(waiting), 1)
        self.assertEqual(read, [])

    def test_a_fault_while_drawing_is_said_and_never_left_drawing(self):
        def broken(pic):
            raise RuntimeError("a fault nobody planned for")

        self.enterContext(mock.patch.object(picture, "_decode", broken))
        self.present(self.make("chart.png", png(64, 36, stripes(64, 36))))
        (blk,) = self.pictures()
        (row,) = blk.lines
        self.assertNotIn("drawing", plain(row))
        self.assertIn("not drawn", plain(row))
        # And the next picture is drawn: one fault does not end the
        # worker.
        self.present(self.make("b.png", png(64, 36, stripes(64, 36))))

    def test_the_worker_ends_by_itself(self):
        p = self.make("chart.png", png(64, 36, stripes(64, 36)))
        self.present(p)
        self.present(self.make("b.png", png(64, 36, stripes(64, 36))))
        alive = [t for t in threading.enumerate() if t.name == "picture"]
        self.assertEqual(alive, [])

    def test_a_stream_found_damaged_says_so_in_place(self):
        import struct
        import zlib

        def chunk(tag, body):
            return (
                struct.pack(">I", len(body))
                + tag
                + body
                + struct.pack(">I", zlib.crc32(tag + body) & 0xFFFFFFFF)
            )

        data = (
            b"\x89PNG\r\n\x1a\n"
            + chunk(b"IHDR", struct.pack(">IIBBBBB", 64, 36, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", b"not zlib at all")
            + chunk(b"IEND", b"")
        )
        self.present(self.make("bad.png", data))
        (blk,) = self.pictures()
        (row,) = blk.lines
        self.assertIn("not drawn", plain(row))
        self.assertIn("damaged", plain(row))


class SharpChartsSmoothPhotos(_Screen):
    def setUp(self):
        super().setUp()
        os.environ[picture.ASK] = "sextants"

    def drawn(self, name: str):
        p = self.make(name, fixture(name))
        self.present(p)
        (blk,) = self.pictures()
        return blk

    def test_the_chart_keeps_its_line_colour(self):
        # matplotlib's first line is #1f77b4.
        def near_blue(rows) -> int:
            got = 0
            for m in re.finditer(r"[34]8;2;(\d+);(\d+);(\d+)", "".join(rows)):
                c = tuple(int(v) for v in m.groups())
                blue = (31, 119, 180)
                got += (
                    sum(abs(a - b) for a, b in zip(c, blue, strict=True)) < 40
                )
            return got

        blk = self.drawn("chart.png")
        self.assertTrue(blk.source[0].flat)
        self.assertGreater(near_blue(blk.lines), 20)
        d = pngread.decode(fixture("chart.png"))
        size = picture.grid(d.w, d.h, "sextants")
        mean = picture.rows(d.sample(*size), self.cols, tier="sextants")
        self.assertEqual(near_blue(mean), 0)

    def test_the_photo_is_drawn_by_the_mean(self):
        blk = self.drawn("photo.png")
        self.assertFalse(blk.source[0].flat)

    def test_every_row_is_one_width_of_one_cell_glyphs(self):
        from prompt_toolkit.utils import get_cwidth

        for name in ("chart.png", "photo.png", "screenshot.png"):
            with self.subTest(name=name):
                self.tr.clear()
                blk = self.drawn(name)
                self.assertLessEqual(len(blk.lines), picture.THUMB_ROWS)
                widths = {render.visible_len(r) for r in blk.lines}
                self.assertEqual(len(widths), 1, widths)
                self.assertLessEqual(widths.pop(), self.cols)
                for ch in set(plain("".join(blk.lines))):
                    self.assertEqual(get_cwidth(ch), 1, f"U+{ord(ch):04X}")

    def test_the_cap_is_as_wide_as_the_picture(self):
        blk = self.drawn("chart.png")
        self.assertEqual(
            render.visible_len(blk.header()), render.visible_len(blk.lines[0])
        )


class TheWindowsHeight(_Screen):
    """At most 24 rows, and fewer where the window has fewer to give: the
    composer, the cap and a few rows of the conversation stay in view."""

    def test_the_room_a_window_gives(self):
        for lines, rows in ((50, 24), (40, 24), (24, 16), (10, 6)):
            with self.subTest(lines=lines):
                with mock.patch.object(picture, "_lines", lambda n=lines: n):
                    self.assertEqual(picture.room(), rows)

    def test_a_tall_picture_in_a_short_window(self):
        self.enterContext(mock.patch.object(picture, "_lines", lambda: 24))
        self.present(self.make("tall.png", png(64, 200, stripes(64, 200))))
        (blk,) = self.pictures()
        self.assertEqual(len(blk.lines), 16)
        # Narrower than its own words, the cap keeps them.
        self.assertLessEqual(
            render.visible_len(blk.lines[0]), render.visible_len(blk.header())
        )


class AScreenLook(_Screen):
    def test_its_picture_waits_behind_its_cap(self):
        p = self.make("shot.png", png(64, 36, stripes(64, 36)))
        self.look(p)
        (blk,) = self.pictures()
        self.assertTrue(blk.collapsed)
        head = plain(blk.header())
        self.assertIn("calculator", head)
        self.assertIn("⋯", head)


class AScreenLookThatCannotBeDrawn(_Screen):
    def test_says_nothing_more_than_its_row(self):
        os.environ.pop("COLORTERM")
        os.environ["TERM"] = "xterm"
        p = self.make("shot.png", png(64, 36, stripes(64, 36)))
        self.look(p)
        self.assertEqual(self.pictures(), [])
        self.assertNotIn("picture", "\n".join(self.screen_text()))


class ABrokenFile(_Screen):
    def test_draws_nothing_and_keeps_the_batch(self):
        # A PNG header with no pixels, the present tests' own fixture.
        import struct
        import zlib

        def chunk(tag, body):
            return (
                struct.pack(">I", len(body))
                + tag
                + body
                + struct.pack(">I", zlib.crc32(tag + body) & 0xFFFFFFFF)
            )

        head = b"\x89PNG\r\n\x1a\n" + chunk(
            b"IHDR", struct.pack(">IIBBBBB", 8, 8, 8, 6, 0, 0, 0)
        )
        a = self.make("a.png", head + chunk(b"IEND", b""))
        b = self.make("b.png", head + chunk(b"IEND", b""))
        self.present(a)
        self.present(b)
        self.assertEqual(self.pictures(), [])
        calls = [x for x in self.tr.blocks.values() if x.kind == "call"]
        self.assertEqual(len(calls), 1)
        self.assertNotIn("picture", "\n".join(self.screen_text()))


class APipeWhereThePictureWas(unittest.TestCase):
    def test_a_fifo_is_refused_without_waiting(self):
        import threading

        with tempfile.TemporaryDirectory() as d:
            fifo = os.path.join(d, "shot.png")
            os.mkfifo(fifo)
            got = []

            def read():
                try:
                    picture._read(fifo)
                    got.append("read")
                except pngread.Refused as e:
                    got.append(str(e))

            th = threading.Thread(target=read, daemon=True)
            th.start()
            th.join(1.0)
            if th.is_alive():  # release it, so a red run ends
                os.close(os.open(fifo, os.O_WRONLY | os.O_NONBLOCK))
            self.assertFalse(th.is_alive(), "the read waited on a pipe")
            self.assertEqual(got, ["not a regular file"])

    def test_a_file_is_still_read(self):
        """The control."""
        with tempfile.TemporaryDirectory() as d:
            f = os.path.join(d, "a.png")
            Path(f).write_bytes(pngread.SIGNATURE + b"rest")
            self.assertEqual(picture._read(f), pngread.SIGNATURE + b"rest")


class WhatCannotBeDrawnIsSaidInOneLine(_Screen):
    def line(self) -> str:
        found = [
            ln
            for ln in self.screen_text()
            if "picture" in ln and "▀" not in ln
        ]
        self.assertEqual(len(found), 1, self.screen_text())
        return found[0]

    def test_sixteen_colours(self):
        os.environ.pop("COLORTERM")
        os.environ["TERM"] = "xterm"
        p = self.make("chart.png", png(64, 36, stripes(64, 36)))
        self.present(p)
        self.assertEqual(self.pictures(), [])
        got = self.line()
        self.assertIn("64×36", got)
        self.assertIn("16 colours", got)

    def test_no_color(self):
        os.environ["NO_COLOR"] = ""
        p = self.make("chart.png", png(64, 36, stripes(64, 36)))
        self.present(p)
        self.assertEqual(self.pictures(), [])
        self.assertIn("64×36", self.line())

    def test_the_ascii_fallback(self):
        caps.set_ascii(True)
        self.addCleanup(caps.set_ascii, False)
        p = self.make("chart.png", png(64, 36, stripes(64, 36)))
        self.present(p)
        self.assertEqual(self.pictures(), [])
        # The sink's own table spells × as x there.
        self.assertIn("64x36", self.line())

    def test_a_png_the_reader_refuses(self):
        import struct
        import zlib

        def chunk(tag, body):
            return (
                struct.pack(">I", len(body))
                + tag
                + body
                + struct.pack(">I", zlib.crc32(tag + body) & 0xFFFFFFFF)
            )

        data = (
            b"\x89PNG\r\n\x1a\n"
            + chunk(b"IHDR", struct.pack(">IIBBBBB", 30, 20, 8, 2, 0, 0, 1))
            + chunk(b"IDAT", zlib.compress(b"\0" * 64))
            + chunk(b"IEND", b"")
        )
        p = self.make("odd.png", data)
        self.present(p)
        self.assertEqual(self.pictures(), [])
        got = self.line()
        self.assertIn("30×20", got)
        self.assertIn("interlaced", got)

    def test_a_jpeg_names_its_size(self):
        import struct

        sof = b"\xff\xc0" + struct.pack(">HBHH", 11, 8, 480, 640) + b"\x01"
        p = self.make("photo.jpg", b"\xff\xd8" + sof + bytes(32))
        self.present(p)
        self.assertEqual(self.pictures(), [])
        self.assertIn("640×480", self.line())


class AFileNameIsText(_Screen):
    """A file name is any bytes but `/` and NUL, so it is somebody else's text
    on the screen: an OSC that retitles the window, an SGR that recolours what
    follows."""

    NAME = "a\x1b]0;x\x07b\x1b[31mc.png"

    def assert_clean(self, row: str):
        self.assertNotIn("\x07", row)
        self.assertNotIn("\x1b]", row)
        self.assertNotIn("\x1b[31m", row)
        # Every escape left is one this program wrote: an SGR of its
        # own.
        self.assertNotIn("\x1b", re.sub(r"\x1b\[[0-9;]*m", "", row))

    def raw_rows(self) -> list[str]:
        out: list[str] = []
        for i, ln in enumerate(self.tr.lines):
            b = self.tr.blocks.get(i)
            out.extend((b.render() if b else ln).split("\n"))
        return out

    def test_no_escape_reaches_the_cap(self):
        p = self.make(self.NAME, png(64, 36, stripes(64, 36)))
        self.present(p)
        (blk,) = self.pictures()
        for row in (blk.summary, blk.header(), *self.raw_rows()):
            self.assert_clean(row)
        self.assertIn("abc.png", blk.header())

    def test_a_name_that_needed_cleaning_opens_nothing(self):
        p = self.make(self.NAME, png(64, 36, stripes(64, 36)))
        self.present(p)
        (blk,) = self.pictures()
        self.assertEqual(blk.targets, {})

    def test_nor_the_line_said_in_its_place(self):
        with mock.patch.object(picture, "cannot", return_value="no colour"):
            p = self.make(self.NAME, png(64, 36, stripes(64, 36)))
            self.present(p)
        rows = self.raw_rows()
        self.assertTrue(any("not drawn" in r for r in rows), rows)
        for row in rows:
            self.assert_clean(row)


class AFrameIsALookup(_Screen):
    """An open picture in the last 400 rows was parsed again on every frame:
    about ten microseconds a cell, 24 ms a frame for a photograph, twenty
    frames a second while tokens stream."""

    def frame(self) -> list:
        get_line, count = self.tr.rows()
        return [get_line(i) for i in range(count)]

    def same(self, got: list, whole: list) -> None:
        # Parsed apart, a seam loses the empty fragment a newline
        # leaves behind it, which draws nothing
        def drawn(lines):
            return [[f for f in ln if f[1]] for ln in lines]

        self.assertEqual(len(got), len(whole))
        self.assertEqual(drawn(got), drawn(whole))

    def picture_parses(self, fn) -> int:
        from yvsai.ui import screen

        real = screen._parse
        seen = []

        def counting(text):
            if "▀" in text:
                seen.append(len(text))
            return real(text)

        with mock.patch.object(screen, "_parse", counting):
            fn()
        return len(seen)

    def setUp(self):
        super().setUp()
        self.tr.write("before \x1b[38;2;1;2;3mcoloured\x1b[0m\n")
        self.present(self.make("a.png", png(64, 36, stripes(64, 36))))
        self.tr.write("after\n")

    def test_two_frames_parse_the_picture_once(self):
        def two_frames():
            self.frame()
            self.tr.write("token")
            self.frame()

        self.assertEqual(self.picture_parses(two_frames), 1)

    def test_the_rows_are_the_rows_a_whole_parse_makes(self):
        from prompt_toolkit.formatted_text.utils import split_lines

        from yvsai.ui import screen

        self.frame()
        self.tr.write("token")
        got = self.frame()
        whole = list(split_lines(screen._parse(self.tr._tail_text)))
        self.same(got, whole)

    def test_a_picture_after_an_open_colour_is_parsed_with_it(self):
        # Style carries across a newline, so rows parsed apart equal
        # rows parsed together only where the state before them is
        # default.
        from prompt_toolkit.formatted_text.utils import split_lines

        from yvsai.ui import screen

        tr = Transcript()
        tr.write("\x1b[31mleft red\n")
        px = pngread.thumbnail(png(16, 8, stripes(16, 8)), 160, 32)
        red = tr.add_block("picture", picture.rows(px, 80), "  cap")
        tr.toggle(red)
        tr.write("\x1b[0mreset\n")
        clean = tr.add_block("picture", picture.rows(px, 80), "  cap2")
        tr.toggle(clean)
        tr.write("end\n")
        get_line, count = tr.rows()
        got = [get_line(i) for i in range(count)]
        self.same(got, list(split_lines(screen._parse(tr._tail_text))))
        self.assertIsNone(red.frags)
        self.assertIsNotNone(clean.frags)

    def test_a_resize_parses_it_again(self):
        def resized():
            self.frame()
            self.resize(60)
            self.frame()

        self.assertEqual(self.picture_parses(resized), 2)
        # And what the frame draws is the new width's rows, not the
        # cache.
        drawn = ["".join(f[1] for f in ln) for ln in self.frame()]
        pic = [r for r in drawn if "▀" in r]
        self.assertTrue(pic)
        for r in pic:
            self.assertLessEqual(len(r), 60)

    def test_a_skin_switch_recolours_it_from_the_cache(self):
        # On the screen the cap is written in a role's sentinel, and
        # the live skin is mapped onto it as each frame is drawn
        # (`ui/roles.py`).
        from prompt_toolkit.styles import Style

        from yvsai.ui import roles

        one, two = theme.get("fool"), theme.get("ledger")
        self.assertNotEqual(one.border, two.border)
        self.tr.clear()
        render.end_batch()
        self.t = roles.sentinel_theme(one)
        self.present(self.make("s.png", png(64, 36, stripes(64, 36))))
        mapping = roles.RoleColours(one)
        style = Style([])

        def drawn() -> tuple[str, str]:
            for ln in self.frame():
                for frag_style, text in ln:
                    if "◤" in text:
                        cap = frag_style
                    if "▀" in text:
                        pixel = frag_style
            to = mapping.transform_attrs
            return (
                to(style.get_attrs_for_style_str(cap)).color,
                to(style.get_attrs_for_style_str(pixel)).color,
            )

        before = drawn()
        self.assertEqual(before[0], one.border.lstrip("#").lower())

        def switched():
            mapping.set(two)
            self.tr.write("token")
            nonlocal after
            after = drawn()

        after = None
        self.assertEqual(self.picture_parses(switched), 0)
        self.assertEqual(after[0], two.border.lstrip("#").lower())
        self.assertEqual(after[1], before[1])


class AResize(_Screen):
    def test_a_narrower_window_redraws_the_picture_to_fit(self):
        p = self.make("wide.png", png(200, 30, stripes(200, 30)))
        self.present(p)
        (blk,) = self.pictures()
        wide = render.visible_len(blk.lines[0])
        self.assertGreater(wide, 60)
        self.resize(60)
        (blk,) = self.pictures()
        for row in [blk.summary, *blk.lines]:
            self.assertLessEqual(render.visible_len(row), 60)
        self.assertEqual(
            render.visible_len(blk.header()), render.visible_len(blk.lines[0])
        )

    def test_drawn_narrow_then_widened_every_row_still_opens_the_file(self):
        # First drawn at 40 columns, the picture is a few rows
        self.cols = 40
        p = self.make("wide.png", png(200, 30, stripes(200, 30)))
        self.present(p)
        (blk,) = self.pictures()
        narrow = len(blk.lines)
        self.resize(220)
        (blk,) = self.pictures()
        self.assertGreater(len(blk.lines), narrow)
        for i in range(len(blk.lines)):
            self.assertEqual(blk.targets.get(i), str(p))

    def test_a_long_name_is_shortened_and_the_size_kept(self):
        name = "a-really-quite-long-file-name-for-a-chart-名前.png"
        self.cols = 60
        p = self.make(name, png(64, 36, stripes(64, 36)))
        self.present(p)
        (blk,) = self.pictures()
        head = blk.header()
        self.assertLessEqual(render.visible_len(blk.summary), 60)
        self.assertIn("picture", head)
        self.assertIn("64×36", head)
        self.assertIn("…", head)

    def test_a_wider_window_never_grows_it_past_its_own_size(self):
        p = self.make("chart.png", png(64, 36, stripes(64, 36)))
        self.present(p)
        (blk,) = self.pictures()
        before = list(blk.lines)
        self.resize(200)
        self.assertEqual(blk.lines, before)


if __name__ == "__main__":
    unittest.main()
