from __future__ import annotations

import re
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.ui import fog, theme  # noqa: E402
from yvsai.ui.render import visible_len  # noqa: E402

T = theme.get("fool")

# Every width worth checking: a narrow terminal, the common ones, and a wide
# one.
WIDTHS = (50, 60, 72, 80, 96, 100, 120, 160)

ROWS = {
    "ascii": fog.Row(
        "⧫", "Read", "/home/sam/yvsai/pyproject.toml", "1-12 of 129"
    ),
    "cjk path": fog.Row(
        "⧫", "Read", "/home/sam/文档/項目/読み込み/설정.toml", "1-12 of 129"
    ),
    "cjk result": fog.Row("⧫", "Bash", "/tmp/x.sh", "一二三 の 四五六"),
    "emoji path": fog.Row(
        "⧫", "Read", "/home/sam/🎵🎵🎵/sounds.wav", "exit 0"
    ),
    "short cjk": fog.Row("⧫", "Bash", "echo 设置", "exit 0"),
    "empty": fog.Row("✵", "Think", "", ""),
    "no result": fog.Row(
        "◍", "Fetch", "https://example.com/a/very/long/path", ""
    ),
}


def bare(markup: str) -> str:
    return re.sub(r"\[/?[^\]]*\]", "", markup)


class NoRowIsEverTooWide(unittest.TestCase):
    def test_plain_never_exceeds_the_width(self):
        for name, row in ROWS.items():
            for cols in WIDTHS:
                with self.subTest(row=name, cols=cols):
                    got = visible_len(fog.plain(row, cols))
                    self.assertLessEqual(got, cols, f"{got} cells in {cols}")

    def test_markup_never_exceeds_the_width(self):
        # The one that actually reaches the screen. plain() is used by
        # the re-bake and by tests
        for name, row in ROWS.items():
            for cols in WIDTHS:
                with self.subTest(row=name, cols=cols):
                    got = visible_len(bare(fog.markup(row, T, cols)))
                    self.assertLessEqual(got, cols, f"{got} cells in {cols}")

    def test_the_two_renderers_agree_on_width(self):
        for name, row in ROWS.items():
            for cols in WIDTHS:
                with self.subTest(row=name, cols=cols):
                    self.assertEqual(
                        visible_len(fog.plain(row, cols)),
                        visible_len(bare(fog.markup(row, T, cols))),
                        "plain and markup disagree, so a resize re-bake "
                        "would move the row",
                    )


class TheBandStaysAColumn(unittest.TestCase):
    """The point of all of the above: the results line up."""

    def test_an_ascii_row_is_exactly_the_width_asked_for(self):
        # The control.
        for cols in WIDTHS:
            with self.subTest(cols=cols):
                self.assertEqual(
                    visible_len(fog.plain(ROWS["ascii"], cols)), cols
                )

    def test_every_row_ends_in_the_same_column(self):
        for cols in WIDTHS:
            with self.subTest(cols=cols):
                ends = {
                    visible_len(fog.plain(row, cols)) for row in ROWS.values()
                }
                self.assertEqual(
                    ends, {cols}, "rows of different widths in one band"
                )

    def test_the_result_is_flush_right_whatever_the_argument_holds(self):
        for name in ("ascii", "cjk path", "emoji path"):
            with self.subTest(row=name):
                line = fog.plain(ROWS[name], 80).rstrip()
                self.assertTrue(
                    line.endswith(("1-12 of 129", "exit 0")), repr(line[-20:])
                )


if __name__ == "__main__":
    unittest.main()
