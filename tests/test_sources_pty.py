"""The Sources fold in a real terminal, and what a click on it opens."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tests"))

from pty_screen import HAVE_PYTE, Driver, FeedHandler  # noqa: E402
from test_present_pty import click, row_with  # noqa: E402

AX = "https://www.hetzner.com/dedicated-rootserver/matrix-ax/"
SB = "https://www.hetzner.com/sb/"
VPS = "https://www.netcup.com/en/server/vps"

ANSWER = (
    "Dedicated AX-series boxes start around EUR 39/mo, and the auction "
    "has the same hardware cheaper if you can wait a week.\n\n"
    "**Sources:**\n"
    f"- [Hetzner AX servers]({AX})\n"
    f"- [Hetzner Server Auction]({SB})\n"
    f"- [netcup vServer]({VPS})\n"
)


class SourcesHandler(FeedHandler):
    """One cheap round so the band exists, then an answer that cites."""

    def rounds(self):
        return [
            (
                "First the cheap check, so the band has a row in it.",
                "bash",
                {"command": "echo one-two-three"},
            )
        ]

    def final(self) -> str:
        return ANSWER


@unittest.skipUnless(HAVE_PYTE, "pyte is not installed")
class TheSourcesBand(unittest.TestCase):
    def test_the_band_folds_the_section_and_a_click_opens_a_page(self):
        with Driver(cols=100, rows=44, handler=SourcesHandler) as d:
            frames = d.run([("turn", b"do the task\r", 60.0, b"Sources")])
            band = frames["turn"]
            screen = "\n".join(band)

            head = row_with(band, "Sources")
            self.assertIn("⌁", band[head], band[head])
            self.assertIn("3 pages · 2 sites", band[head], band[head])

            self.assertNotIn("https://", screen, screen)

            # 3. Open it.
            frames = d.run([("open", click(6, head), 3.0)])
            body = frames["open"]
            shown = "\n".join(body)
            self.assertIn("hetzner.com", shown)
            self.assertIn("netcup.com", shown)
            self.assertIn("└", shown, shown)
            page = row_with(body, "Hetzner Server Auction")

            d.run([("plain", click(6, page), 3.0)])
            opened = d.opened()

        self.assertEqual(opened, [SB])


if __name__ == "__main__":
    unittest.main()
