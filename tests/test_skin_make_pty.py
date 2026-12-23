"""`skin_make`'s card in a real terminal, with the look worn under it."""

from __future__ import annotations

import json
import sys
import unittest
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tests"))

from pty_screen import HAVE_PYTE, Driver, FeedHandler  # noqa: E402

from yvsai.ui import theme  # noqa: E402

KELP = {
    "name": "kelp",
    "blurb": "kelp under cold water",
    "base": "tidepool",
    "seeds": {"primary": "#6cc3d4", "accent": "#D9B98F"},
}


class SkinHandler(FeedHandler):
    """Load the tool, then make the theme."""

    def rounds(self):
        return [
            (
                "The look is one call away.",
                "tool_search",
                {"names": ["skin_make"]},
            ),
            ("Now the theme itself.", "skin_make", dict(KELP)),
        ]


def ground(d: Driver) -> str:
    """The background most cells carry."""
    return Counter(
        d.screen.buffer[r][c].bg for r in range(d.rows) for c in range(d.cols)
    ).most_common(1)[0][0]


def hexof(h: str) -> str:
    return h.lstrip("#").lower()


@unittest.skipUnless(HAVE_PYTE, "pyte is a dev dependency")
class TheLookIsWornUnderItsCard(unittest.TestCase):
    """Night is the time a terminal that answers nothing about its background
    gets, which pyte is."""

    fool = hexof(theme.get("fool", "night").ground)
    kelp = hexof(theme.from_seeds("kelp", dict(KELP))[0]["night"].ground)

    def boot(self):
        d = Driver(
            cols=100,
            rows=40,
            handler=SkinHandler,
            env={"COLORTERM": "truecolor"},
        )
        d.__enter__()
        self.addCleanup(d.__exit__, None, None, None)
        self.assertEqual(ground(d), self.fool, "booted in another look")
        return d

    def card(self, d):
        d.run([("card", b"do the task\r", 60.0, b"approve")])
        d._pump(1.0)
        frame = "\n".join(d.snap())
        self.assertIn("kelp", frame)
        self.assertIn("tidepool", frame)
        return frame

    def test_the_skins_differ_where_this_test_looks(self):
        # The control: two grounds alike would pass everything below.
        self.assertNotEqual(self.fool, self.kelp)

    def test_a_no_sends_the_old_look_back_and_writes_nothing(self):
        d = self.boot()
        self.card(d)
        self.assertEqual(ground(d), self.kelp, "not worn under the card")
        d.run([("no", b"d", 30.0, b"Turn")])
        d._pump(1.0)
        self.assertEqual(ground(d), self.fool)
        self.assertFalse(Path(d.home, "themes", "kelp.json").exists())

    def test_a_yes_keeps_it_and_writes_the_file(self):
        d = self.boot()
        self.card(d)
        self.assertEqual(ground(d), self.kelp)
        d.run([("yes", b"o", 30.0, b"Turn")])
        d._pump(1.0)
        self.assertEqual(ground(d), self.kelp)
        path = Path(d.home, "themes", "kelp.json")
        data = json.loads(path.read_text())
        self.assertEqual(data["base"], "tidepool")
        self.assertEqual(data["seeds"]["primary"], "#6CC3D4")
        saved = json.loads(Path(d.home, "settings.json").read_text())
        self.assertEqual(saved.get("_skin"), "kelp")


if __name__ == "__main__":
    unittest.main()
