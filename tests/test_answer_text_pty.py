from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tests"))

from pty_screen import HAVE_PYTE, Driver, FeedHandler  # noqa: E402
from test_present_pty import click  # noqa: E402

ANSWER = (
    "Gold is at about $3,652 per troy ounce. That is Friday's "
    "(2026-11-27) close, up 2.41% on the day. The market is closed for "
    "the weekend.\n\nThe agent found two sources that differ by about "
    "$15:\n\n| Source | Price (USD/oz) | Timestamp |\n|---|---|---|\n"
    "| goldprice.com | $3,652.33 | Friday close, no clock time on the "
    'page |\n| jmbullion.com | $3,667.48 | "last updated 11/28/2026 '
    '6:25 AM EST" |\n\nJM Bullion is the outlier, about 0.4% higher. '
    "The agent also saw a goldprice.org snippet of $3,653.98 at "
    '"Nov 28, 02:36 NY time", but it couldn\'t confirm that on the '
    "fetched page. I'd use about $3,652–3,654.\n\nThe agent's report "
    "was marked partial because no fetched page gave a clock time for "
    "Friday's close. The agent is finished.\n\nSources:\n"
    "- https://goldprice.com/gold-price-today/2026-11-27\n"
    "- https://www.jmbullion.com/charts/gold-price/"
)


class GoldHandler(FeedHandler):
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


def _row(band: list[str], text: str, after: int = -1) -> int:
    for i, row in enumerate(band):
        if i > after and text in row:
            return i
    raise AssertionError(f"{text!r} is on no row:\n" + "\n".join(band))


@unittest.skipUnless(HAVE_PYTE, "pyte is not installed")
class TheGoldAnswer(unittest.TestCase):
    def check(self, cols: int) -> None:
        with Driver(cols=cols, rows=50, handler=GoldHandler) as d:
            frames = d.run([("turn", b"do the task\r", 60.0, b"pages")])
            band = frames["turn"]
            fold = _row(band, "2 pages · 2 sites")
            opened = d.run([("open", click(6, fold), 3.0)])["open"]
        screen = "\n".join(band)

        self.assertIn("Gold is at about $3,652 per", screen, screen)
        self.assertIn("snippet of $3,653.98", screen, screen)

        head = _row(band, "Price (USD/oz)")
        self.assertEqual(band[head - 1].strip(" ┆"), "", screen)
        self.assertIn("about $15:", band[head - 2], screen)
        self.assertTrue(band[head + 1].strip(" ┆").startswith("──"), screen)
        self.assertIn("goldprice.com", band[head + 2], screen)
        self.assertIn("jmbullion.com", band[head + 3], screen)

        self.assertIn("⌁", band[fold], band[fold])
        self.assertIn("Sources", band[fold], band[fold])
        self.assertNotIn("https://", screen, screen)
        self.assertIn("The agent is finished.", screen, screen)
        shown = "\n".join(opened)
        below = _row(opened, "2 pages · 2 sites")
        host = _row(opened, "goldprice.com", after=below)
        self.assertIn(
            "└ /gold-price-today/2026-11-27", opened[host + 1], shown
        )
        host = _row(opened, "jmbullion.com", after=below)
        self.assertIn("└ /charts/gold-price", opened[host + 1], shown)
        self.assertEqual(
            "\n".join(opened[below:]).count("jmbullion.com"), 1, shown
        )

    def test_at_eighty_columns(self):
        self.check(80)

    def test_at_one_hundred_and_twenty_columns(self):
        self.check(120)


if __name__ == "__main__":
    unittest.main()
