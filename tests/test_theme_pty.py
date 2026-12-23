"""Themes under a real terminal: the grid, not the fragments."""

from __future__ import annotations

import os
import select
import sys
import time
import unittest
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from pty_screen import HAVE_PYTE, Driver  # noqa: E402

from yvsai.ui import theme  # noqa: E402

SENTINEL = b";2;1;2;"
DOWN, ESC = b"\x1b[B", b"\x1b"
# The skin picker's frame, and the ground of the row under fool, the skin a
# home starts in: the picker lists skins in `theme.SKINS` order.
BOX = "┌╴Skin"


def hexof(h: str) -> str:
    return h.lstrip("#").lower()


_SKINS = list(theme.SKINS)
NEXT = hexof(theme.get(_SKINS[_SKINS.index("fool") + 1], "night").ground)


class _Raw(Driver):
    """The driver, keeping every byte the program wrote."""

    def __enter__(self):
        self.raw = bytearray()
        return super().__enter__()

    def _pump(self, secs: float) -> None:
        end = time.time() + secs
        while time.time() < end:
            r, _, _ = select.select([self.fd], [], [], 0.1)
            if not r:
                continue
            try:
                chunk = os.read(self.fd, 65536)
            except OSError:
                return
            if not chunk:
                return
            self.raw += chunk
            self.stream.feed(chunk)

    def type(self, keys: bytes, until: str | None = None, secs=20.0):
        os.write(self.fd, keys)
        if until is None:
            self._pump(secs)
            return
        self._pump_until(until.encode(), secs)
        self._pump(0.8)

    def text(self) -> str:
        return "\n".join(self.screen.display)

    def cells(self):
        for row in range(self.rows):
            line = self.screen.buffer[row]
            for col in range(self.cols):
                yield row, col, line[col]

    def ground(self) -> str:
        """The background most cells carry."""
        return Counter(c.bg for _, _, c in self.cells()).most_common(1)[0][0]

    def ground_above(self, word: str) -> str:
        """The background most cells carry on the rows above the first holding
        `word`: a dialog's own glass covers more of the screen than the ground
        left beside it."""
        top = next(
            i for i, text in enumerate(self.screen.display) if word in text
        )
        return Counter(
            c.bg for r, _, c in self.cells() if r < top
        ).most_common(1)[0][0]

    def fgs_of(self, word: str) -> list[str]:
        for row, text in enumerate(self.screen.display):
            col = text.find(word)
            if col >= 0:
                line = self.screen.buffer[row]
                return [line[col + i].fg for i in range(len(word))]
        raise AssertionError(f"{word!r} is not on screen")


def boot(cls, **env):
    d = _Raw(cols=100, rows=40, env=env)
    d.__enter__()
    cls.addClassCleanup(d.__exit__, None, None, None)
    return d


@unittest.skipUnless(HAVE_PYTE, "pyte is a dev dependency")
class InTruecolour(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        d = cls.d = boot(cls, COLORTERM="truecolor")
        night = hexof(theme.get("fool", "night").ground)
        cls.boot_ground = d.ground()
        cls.boot_sentinels = [
            (r, c)
            for r, c, cell in d.cells()
            if cell.fg.startswith("0102") or cell.bg.startswith("0102")
        ]
        d.type(b"/skin", secs=0.6)
        d.type(b"\r", until=BOX)
        cls.picker_open = BOX in d.text()
        d.type(DOWN, secs=1.2)
        cls.previewed = d.ground_above(BOX)
        d.type(ESC, secs=1.5)
        cls.escaped = d.ground()
        cls.closed = BOX not in d.text()
        d.type(b"/skin", secs=0.6)
        d.type(b"\r", until=BOX)
        d.type(DOWN, secs=1.2)
        d.type(b"\r", secs=1.5)
        cls.kept = d.ground()
        cls.night = night
        d.type(b"hi\r", until="pong")
        cls.pong_before = d.fgs_of("pong")
        d.type(b"/skin ledger day\r", until="ledger")
        cls.pong_after = d.fgs_of("pong")
        cls.day_ground = d.ground()
        d.type(b"qwzx", secs=1.0)
        cls.typed = d.fgs_of("qwzx")
        d.type(b"\x7f" * 4, secs=0.6)
        d.type(b"/skin clear\r", until="ground clear")
        cls.clear_ground = d.ground()
        d.__exit__(None, None, None)
        cls.raw = bytes(d.raw)

    def test_the_ground_is_painted_at_boot(self):
        self.assertEqual(self.boot_ground, self.night)

    def test_no_sentinel_on_the_grid(self):
        self.assertEqual(self.boot_sentinels, [])

    def test_no_sentinel_in_any_byte_written(self):
        self.assertGreater(len(self.raw), 1000)
        self.assertNotIn(SENTINEL, self.raw)

    def test_the_picker_previews_and_escape_takes_it_back(self):
        self.assertTrue(self.picker_open)
        self.assertEqual(self.previewed, NEXT)
        self.assertNotEqual(NEXT, self.night)
        self.assertEqual(self.escaped, self.night)
        self.assertTrue(self.closed)

    def test_enter_keeps_the_preview(self):
        self.assertEqual(self.kept, NEXT)

    def test_a_line_from_before_the_switch_takes_the_new_skin(self):
        self.assertNotEqual(self.pong_before, self.pong_after)
        self.assertEqual(
            self.day_ground, hexof(theme.get("ledger", "day").ground)
        )

    def test_the_composer_text_is_the_themes_not_the_terminals(self):
        self.assertNotIn("default", self.typed)
        self.assertEqual(
            set(self.typed), {hexof(theme.get("ledger", "day").text)}
        )

    def test_clear_paints_no_ground(self):
        self.assertEqual(self.clear_ground, "default")


@unittest.skipUnless(HAVE_PYTE, "pyte is a dev dependency")
class AtTwoHundredFiftySixColours(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        d = cls.d = boot(cls, COLORTERM=None)
        d.type(b"hi\r", until="pong")
        d.type(b"/qq what\r", secs=0.5)
        end = time.time() + 20
        while time.time() < end and d.text().count("pong") < 2:
            d._pump(0.3)
        d._pump(0.8)
        cls.answers = d.text().count("pong")
        cls.black = [
            (r, c, cell.data)
            for r, c, cell in d.cells()
            if cell.data.strip() and cell.fg == "000000"
        ]

    def test_the_side_answer_is_on_screen(self):
        self.assertGreaterEqual(self.answers, 2)

    def test_no_text_is_rounded_to_black(self):
        self.assertEqual(self.black, [])


@unittest.skipUnless(HAVE_PYTE, "pyte is a dev dependency")
class LightAutoReachesTheScreen(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        d = boot(cls, COLORTERM="truecolor", COLORFGBG="0;15")
        cls.ground = d.ground()

    def test_a_white_terminal_boots_into_day(self):
        self.assertEqual(self.ground, hexof(theme.get("fool", "day").ground))


if __name__ == "__main__":
    unittest.main()
