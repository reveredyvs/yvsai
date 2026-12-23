"""Nothing is written to the shell before the screen opens or after it closes."""

from __future__ import annotations

import pty
import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import pty_screen as ps  # noqa: E402

try:
    import pyte  # noqa: F401

    HAVE_PYTE = True
except ImportError:  # pragma: no cover
    HAVE_PYTE = False

OPEN, CLOSE = b"\x1b[?1049h", b"\x1b[?1049l"
_ESC = re.compile(
    rb"\x1b\[[0-9;?<=>]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)"
    rb"|\x1b[()][0-9A-B]|\x1b[=>78]"
)


def _visible(part: bytes) -> str:
    return _ESC.sub(b"", part).decode("utf-8", "replace").strip()


@unittest.skipUnless(
    hasattr(pty, "fork") and HAVE_PYTE, "needs a pty and pyte"
)
class NothingInTheShell(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        d = ps.Driver(cols=100, rows=30)
        with d:
            d.run([("quit", b"\x1b\x1b/quit\r", 6.0)])
            # Read before the driver's own exit types its quit
            # again into a terminal the program has already left,
            # which echoes it.
            cls.raw = bytes(d.raw)

    def test_the_control_the_screen_opened_and_closed(self):
        self.assertIn(OPEN, self.raw)
        self.assertIn(CLOSE, self.raw)

    def test_nothing_before_it_opens(self):
        self.assertEqual(_visible(self.raw[: self.raw.find(OPEN)]), "")

    def test_nothing_after_it_closes(self):
        after = self.raw[self.raw.rfind(CLOSE) + len(CLOSE) :]
        self.assertEqual(_visible(after), "")


if __name__ == "__main__":
    unittest.main()
