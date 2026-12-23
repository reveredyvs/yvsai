from __future__ import annotations

import io
import re
import unittest

from tests import SLACK
from yvsai.ui import caps, chart, render, theme

_ANSI = re.compile(r"\x1b\[[0-9;]*m")
T = theme.get(theme.DEFAULT)


def plain(src: str, room: int = 60) -> list[str]:
    return [_ANSI.sub("", r) for r in chart.rows(src, T, room)]


class TheBars(unittest.TestCase):
    def test_a_bar_is_as_long_as_its_share_of_the_largest(self):
        rows = plain("one: 10\ntwo: 5\nthree: 0", 60)
        bars = [r.count("█") for r in rows]
        self.assertEqual(bars[2], 0)
        self.assertGreater(bars[0], 0)
        self.assertAlmostEqual(bars[1] / bars[0], 0.5, delta=0.1)

    def test_eighths_carry_what_a_whole_cell_cannot(self):
        rows = plain("a: 8\nb: 1", 30)
        self.assertTrue(any(c in rows[1] for c in "▏▎▍▌▋▊▉█"))

    def test_the_number_is_shown_as_written(self):
        joined = "\n".join(plain("p50: 1,204 ms\np99: 12.5%"))
        self.assertIn("1,204 ms", joined)
        self.assertIn("12.5%", joined)

    def test_units_and_signs(self):
        joined = "\n".join(plain("a: 3 kB\nb: +4%\nc  5"))
        for text in ("3 kB", "+4%", "5"):
            self.assertIn(text, joined)
        self.assertIn("number", self.reason("a: 3 seconds"))

    def reason(self, src: str) -> str:
        with self.assertRaises(chart.NotDrawn) as cm:
            chart.rows(src, T, 60)
        return str(cm.exception)

    def test_separators(self):
        for src in (
            "a: 3\nb: 4",
            "a | 3\nb | 4",
            "a, 3\nb, 4",
            "a  3\nb  4",
            "a\t3\nb\t4",
        ):
            with self.subTest(src=src):
                rows = plain(src)
                self.assertTrue(rows[0].lstrip().startswith("a"))
                self.assertIn("4", rows[1])

    def test_labels_line_up(self):
        rows = plain("a: 1\nlonger label: 2")
        starts = [
            len(r) - len(r.lstrip("abcdefghijklmnopqrstuvwxyz ")) for r in rows
        ]
        bar_at = [min(r.find(c) for c in "▏▎▍▌▋▊▉█" if c in r) for r in rows]
        self.assertEqual(bar_at[0], bar_at[1], (rows, starts))

    def test_a_wide_window_does_not_stretch_it(self):
        rows = plain("a: 1\nb: 2", 200)
        self.assertLessEqual(max(len(r) for r in rows), chart.MAX_BAR + 10)

    def test_a_long_title_is_cut_on_the_cell(self):
        t = chart.title("title: " + "名" * 60 + "\na: 1")
        self.assertLessEqual(render.visible_len(t), chart.TITLE_W)

    def test_a_title_line(self):
        self.assertEqual(chart.title("title: Latency\na: 1"), "Latency")
        self.assertNotIn("Latency", "\n".join(plain("title: Latency\na: 1")))


class EveryRowMeasures(unittest.TestCase):
    def test_widths(self):
        for room in (20, 40, 76):
            with self.subTest(room=room):
                for r in chart.rows(
                    "名前: 3\nb: 7\na long label name here: 2", T, room
                ):
                    self.assertLessEqual(render.visible_len(r), room)
                    self.assertTrue(r.endswith(render.RESET), repr(r))

    def test_a_label_carries_no_control_characters(self):
        joined = "\n".join(plain("bad\x1b[31m\x07: 3"))
        self.assertNotIn("\x1b", joined)
        self.assertNotIn("\x07", joined)

    def test_ascii(self):
        caps.set_ascii(True)
        self.addCleanup(caps.set_ascii, False)
        for r in plain("a: 3\nb: 7"):
            self.assertTrue(all(ord(c) < 128 for c in r), r)
            self.assertNotIn("█", r)


class WhatIsNotDrawn(unittest.TestCase):
    def reason(self, src: str) -> str:
        with self.assertRaises(chart.NotDrawn) as cm:
            chart.rows(src, T, 60)
        return str(cm.exception)

    def test_a_negative(self):
        self.assertIn("negative", self.reason("a: 3\nb: -2"))

    def test_a_row_with_no_number(self):
        self.assertIn("number", self.reason("a: 3\nb: many"))

    def test_nothing(self):
        self.reason("")
        self.reason("title: only a title")

    def test_hostile_rows_end_quickly(self):
        import time

        for src in (
            "a" + " " * 19990 + "1zzzzzzz",
            "a" + ("1" + " " * 3) * 5000 + "zzzzzzz",
            "a " + "1" * 19990 + " zzzzzzz",
            "title: x" + " " * 19990 + "y\na: 1",
            "\n".join("r" + " " * 300 + "1" for _ in range(60)),
        ):
            with self.subTest(n=len(src)):
                t0 = time.perf_counter()
                try:
                    chart.rows(src, T, 60)
                except chart.NotDrawn:
                    pass
                self.assertLess(time.perf_counter() - t0, 0.2 * SLACK)

    def test_a_row_too_long(self):
        self.assertIn("long", self.reason("a: 1\nb" + " " * 400 + "2"))

    def test_too_many_rows(self):
        self.assertIn(
            "many", self.reason("\n".join(f"r{i}: {i}" for i in range(80)))
        )


class InTheStream(unittest.TestCase):
    def render(self, md: str, cols: int = 80) -> list[str]:
        buf = io.StringIO()
        render.set_sink(buf)
        render.set_width_hook(lambda: cols + 2)
        self.addCleanup(render.set_width_hook, None)
        self.addCleanup(render.set_sink, io.StringIO())
        sw = render.StreamWriter(T, at_line_start=True)
        for ch in md:
            sw.feed(ch)
        sw.finish()
        return [_ANSI.sub("", ln) for ln in buf.getvalue().splitlines()]

    def test_a_chart_block_is_drawn_under_its_cap(self):
        out = self.render("```chart\ntitle: p50\nread: 12\nwrite: 30\n```\n")
        self.assertIn("chart · p50", out[0])
        self.assertTrue(any("█" in r for r in out))
        self.assertNotIn("```", "\n".join(out))

    def test_what_is_not_a_chart_is_its_code(self):
        out = self.render("```chart\na: 3\nb: -1\n```\n")
        self.assertIn("not drawn", out[0])
        self.assertIn("b: -1", "\n".join(out))

    def test_rows_fit_at_sixty(self):
        buf = io.StringIO()
        render.set_sink(buf)
        render.set_width_hook(lambda: 62)
        self.addCleanup(render.set_width_hook, None)
        self.addCleanup(render.set_sink, io.StringIO())
        render.code_block(
            "read: 12\nwrite: 30\nan unusually long label: 4\n", "chart", T
        )
        for r in buf.getvalue().splitlines():
            self.assertLessEqual(render.visible_len(r), 60)


if __name__ == "__main__":
    unittest.main()
