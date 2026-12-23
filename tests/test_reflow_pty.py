"""The real binary, resized under a pty: 120 columns, then 70, then 140, with
the side column shown and hidden at 140.
"""

from __future__ import annotations

import os
import re
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tests"))

from pty_screen import HAVE_PYTE, Driver, FeedHandler  # noqa: E402
from test_media_pty import gradient_png  # noqa: E402

from yvsai.ui.render import visible_len  # noqa: E402

PARA = (
    "Here is what I found after reading the code, and it is longer than "
    "one row so it has to wrap somewhere sensible at every width we try "
    "it at, which is the whole point of reading it at three of them in "
    "a row and checking each."
)
ANSWER = (
    PARA + "\n\n"
    "- a bullet that goes on long enough to wrap onto a second row under "
    "its own words at seventy columns and beyond that\n\n"
    "| name | value |\n|---|---|\n| alpha | 1 |\n| beta | 2 |\n\n"
    "```python\ndef f(x):\n    return x + 1\n```\n\n"
    "```mermaid\ngraph TD\n  A[start] --> B[end]\n```\n\n"
    "$$\\frac{a}{b} = x$$\n\n"
    "And a last line, which ends it."
)
WORDS = PARA.split()


PICTURE: dict[str, str] = {}


class _Rich(FeedHandler):
    def rounds(self):
        return [
            ("Check first.", "bash", {"command": "echo one-two-three"}),
            ("Loading the tool.", "tool_search", {"names": ["present_file"]}),
            ("Here it is.", "present_file", {"path": PICTURE["path"]}),
        ]

    def final(self) -> str:
        return ANSWER


def _settled(d, before: list[str], secs: float = 15.0) -> list[str]:
    """The frame once it has changed and then held still across a pump: the
    resize settles (`Screen.REFLOW_SETTLE`) and its slices run, and a fixed
    wait sized for an idle machine is what the driver warns of."""
    end, last = time.time() + secs, None
    while time.time() < end:
        d._pump(0.4)
        now = d.snap()
        if now != before and now == last:
            return now
        last = now
    return d.snap()


def _body(frame: list[str]) -> list[str]:
    """The frame with the side column cut off, where it is shown: its left edge
    is the one column past the middle that holds a rail."""
    edges: dict[int, int] = {}
    for r in frame:
        for i, ch in enumerate(r):
            if ch == "┆" and i > len(r) // 2:
                edges[i] = edges.get(i, 0) + 1
    if not edges:
        return frame
    edge = max(edges, key=edges.get)
    return [r[:edge] for r in frame]


def _para_rows(frame: list[str]) -> list[str]:
    """The rows the first paragraph is drawn on, from its first word to its
    last."""
    frame = _body(frame)
    start = next(i for i, r in enumerate(frame) if "Here is what I" in r)
    end = next(i for i, r in enumerate(frame) if "checking each." in r)
    return [r.rstrip() for r in frame[start : end + 1]]


def _words(rows: list[str]) -> list[str]:
    return " ".join(r.replace("▎", " ") for r in rows).split()


@unittest.skipUnless(HAVE_PYTE, "pyte is not installed")
class TheFeedFollowsTheWindow(unittest.TestCase):
    """The side column is shown from 110 columns, so at 120 and 140 the
    transcript is what it leaves, and at 70 there is none."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="yvsai-reflow-")
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name) / "gradient.png"
        path.write_bytes(gradient_png(48, 16))
        PICTURE["path"] = str(path)

    def test_120_then_70_then_140_then_the_side_column(self):
        # Tall enough that the banner, the band and the answer are all
        # on screen at the narrowest width.
        env = {"COLORTERM": "truecolor"}
        with Driver(cols=120, rows=120, handler=_Rich, env=env) as d:
            turn = d.run([("turn", b"do the task\r", 60.0, b"ends it.")])
            frames = {"120": turn["turn"]}
            last = frames["120"]
            for cols in (70, 140):
                d.resize(cols)
                last = frames[str(cols)] = _settled(d, last)
            # Hidden at 140 the column gives its width back, and
            # shown again it takes it.
            os.write(d.fd, b"\x1c")
            last = frames["140 alone"] = _settled(d, last)
            os.write(d.fd, b"\x1c")
            frames["140 again"] = _settled(d, last)
        for name, frame in frames.items():
            with self.subTest(frame=name):
                self.the_rest_holds(name, _body(frame))

        height, widest = {}, {}
        for name, frame in frames.items():
            rows = _para_rows(frame)
            height[name] = len(rows)
            widest[name] = max(visible_len(r) for r in rows)
            self.assertEqual(_words(rows), WORDS, name)
            # Each row is the program's, never the terminal's own
            # wrap: a continuation hangs under the gutter.
            for r in rows[1:]:
                self.assertTrue(r.startswith("  "), f"{name}: {r!r}")
            # The blocks below the paragraph are still there, in
            # order.
            text = "\n".join(frame)
            at = [text.index(m) for m in ("alpha", "def f(x)", "ends it.")]
            self.assertEqual(at, sorted(at), name)
        self.assertLessEqual(widest["70"], 68)
        self.assertGreater(height["70"], height["120"])
        # Widened with the column out of the way, the rows run past
        # where the boot's window ended: no dead margin down the right.
        self.assertGreater(widest["140 alone"], 120)
        self.assertLess(height["140 alone"], height["140"])
        self.assertEqual(height["140 again"], height["140"])
        self.assertEqual(
            _para_rows(frames["140 again"]), _para_rows(frames["140"])
        )
        # The band, the code block and the banner follow the window
        # too.
        wide, narrow = _body(frames["140 alone"]), _body(frames["70"])
        self.assertGreater(_rail_edge(wide), _rail_edge(_body(frames["120"])))
        self.assertGreater(_cap(wide, "python"), _cap(narrow, "python"))
        # Wide enough, the sigil and its wordmark; at seventy, the card
        # with the eye at half size
        self.assertTrue(any("██╗" in r for r in wide))
        self.assertFalse(any("██╗" in r for r in narrow))
        self.assertTrue(any("via stub" in r for r in narrow))

    def the_rest_holds(self, name: str, frame: list[str]) -> None:
        text = "\n".join(frame)
        rails = [r.rstrip() for r in _rails(frame)]
        self.assertGreaterEqual(len(rails), 4, text)
        self.assertEqual(len({len(r) for r in rails}), 1, rails)
        # The picture: its cap and its eight rows, none wrapped.
        self.assertIn("picture · gradient.png 48×16", text)
        pic = [r.strip() for r in frame if "▀▀▀▀" in r]
        self.assertEqual(pic, ["▀" * 48] * 8, text)
        # A code block's caps are one width, top and bottom.
        top = _cap_row(frame, "python")
        bottom = next(
            r.strip()
            for r in frame[frame.index(top) :]
            if r.strip().startswith("◣━")
        )
        self.assertEqual(len(top.strip()), len(bottom), text)
        # The banner: its model rows are on screen whole, in whichever
        # of its layouts this width draws, and a box's caps are one
        # width.
        self.assertIn("via stub", text)
        caps = [r.strip() for r in frame if r.strip().startswith("◤━ yvsai")]
        if caps:
            ends = [
                r.strip() for r in frame if re.fullmatch(r"◣━+◢", r.strip())
            ]
            self.assertEqual(len(caps[0]), len(ends[0]), name)


def _rails(frame: list[str]) -> list[str]:
    return [
        r for r in frame if re.match(r"\s*┆ [⧫✵]", r) and "⧫ Turn" not in r
    ]


def _rail_edge(frame: list[str]) -> int:
    return max(len(r.rstrip()) for r in _rails(frame))


def _cap_row(frame: list[str], word: str) -> str:
    return next(r for r in frame if r.strip().startswith(f"◤━ {word}"))


def _cap(frame: list[str], word: str) -> int:
    return len(_cap_row(frame, word).strip())


if __name__ == "__main__":
    unittest.main()
