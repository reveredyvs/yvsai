"""`ground auto` at a real boot: a terminal that answers OSC 11."""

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

QUERY = b"\x1b]11;?"
AUBERGINE = b"\x1b]11;rgb:3030/0a0a/2424\x1b\\\x1b[?62;22c"


def hexof(h: str) -> str:
    return h.lstrip("#").lower()


class _Answering(Driver):
    """The driver as a terminal that knows its own background."""

    reply = AUBERGINE

    def __enter__(self):
        self.answered = 0
        return super().__enter__()

    def _pump(self, secs: float) -> None:
        end = time.time() + secs
        while time.time() < end:
            r, _, _ = select.select([self.fd], [], [], 0.05)
            if not r:
                continue
            try:
                chunk = os.read(self.fd, 65536)
            except OSError:
                return
            if not chunk:
                return
            self.raw += chunk
            if QUERY in chunk:
                os.write(self.fd, self.reply)
                self.answered += 1
            self.stream.feed(chunk)

    def cells(self):
        for row in range(self.rows):
            line = self.screen.buffer[row]
            for col in range(self.cols):
                yield row, col, line[col]

    def fgs_of(self, word: str) -> list[str]:
        for row, text in enumerate(self.screen.display):
            col = text.find(word)
            if col >= 0:
                line = self.screen.buffer[row]
                return [line[col + i].fg for i in range(len(word))]
        raise AssertionError(f"{word!r} is not on screen")


@unittest.skipUnless(HAVE_PYTE, "pyte is a dev dependency")
class OnAnAubergineTerminal(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        d = cls.d = _Answering(
            cols=100, rows=40, env={"COLORTERM": "truecolor"}
        )
        d.__enter__()
        cls.addClassCleanup(d.__exit__, None, None, None)
        d._pump(1.0)
        cls.grounds = Counter(c.bg for _, _, c in d.cells())
        cls.inks = Counter(c.fg for _, _, c in d.cells() if c.data.strip())
        os.write(d.fd, b"qwzx")
        d._pump(1.0)
        cls.typed = d.fgs_of("qwzx")

    def test_the_terminal_was_asked_once(self):
        self.assertEqual(self.d.answered, 1)

    def test_no_ground_is_painted(self):
        ground, _ = self.grounds.most_common(1)[0]
        self.assertEqual(ground, "default")
        self.assertNotIn(
            hexof(theme.get("fool", "night").ground), self.grounds
        )

    def test_the_text_is_the_fitted_text(self):
        on, why = theme.on_terminal("fool", "#300A24")
        self.assertIsNone(why)
        self.assertEqual(set(self.typed), {hexof(on.text)})

    def test_the_rest_is_fitted_to_the_terminals_colour(self):
        # Fool's text holds on aubergine as it is, so it cannot tell
        # the two fits apart
        on, _ = theme.on_terminal("fool", "#300A24")
        night = theme.get("fool", "night")
        for role in ("muted", "border"):
            with self.subTest(role=role):
                self.assertNotEqual(getattr(on, role), getattr(night, role))
                self.assertIn(hexof(getattr(on, role)), self.inks)
                self.assertNotIn(hexof(getattr(night, role)), self.inks)


if __name__ == "__main__":
    unittest.main()
