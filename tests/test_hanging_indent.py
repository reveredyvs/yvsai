"""A line that wraps stays inside its own gutter."""

from __future__ import annotations

import re
import sys
import unittest
from io import StringIO
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.ui import render  # noqa: E402
from yvsai.ui import theme  # noqa: E402

LONG = (
    "settings: max_tokens: 1024 was the old default and was frozen into "
    "your settings file so it outvoted the program — using -1 instead. "
    "`/set max_tokens 1024` pins it back if you want it."
)


class Sink(StringIO):
    def isatty(self):
        return True


def drawn(fn, *a, cols: int = 80) -> list[str]:
    sink = Sink()
    render.set_sink(sink)
    render.set_width_hook(lambda: cols)
    try:
        fn(*a)
    finally:
        render.set_sink(None)
        render.set_width_hook(None)
    plain = re.sub(r"\x1b\[[0-9;?]*[ -/]*[@-~]", "", sink.getvalue())
    return [ln.rstrip() for ln in plain.split("\n") if ln.strip()]


class Continuations(unittest.TestCase):
    def setUp(self):
        self.t = theme.get(theme.DEFAULT)

    def test_a_warning_hangs_under_its_own_text(self):
        rows = drawn(render.warn, LONG, self.t)
        self.assertGreater(len(rows), 1, "the fixture is not long enough")
        for r in rows[1:]:
            self.assertTrue(
                r.startswith("    "),
                f"continuation at column {len(r) - len(r.lstrip())}: {r!r}",
            )

    def test_your_own_message_hangs_under_itself(self):
        rows = drawn(render.user_line, LONG, self.t)
        self.assertGreater(len(rows), 1)
        for r in rows[1:]:
            self.assertTrue(
                r.startswith("  "), f"continuation at column 0: {r!r}"
            )

    def test_ok_and_error_and_info_too(self):
        for fn, pad in (
            (render.ok, "    "),
            (render.error, "    "),
            (render.info, "  "),
        ):
            with self.subTest(fn=fn.__name__):
                rows = drawn(fn, LONG, self.t)
                self.assertGreater(len(rows), 1)
                for r in rows[1:]:
                    self.assertTrue(r.startswith(pad), f"{fn.__name__}: {r!r}")

    def test_nothing_is_lost_in_the_wrapping(self):
        rows = drawn(render.warn, LONG, self.t)
        got = " ".join(" ".join(rows).split())
        self.assertIn("`/set max_tokens 1024` pins it back", got)
        self.assertEqual(got.replace("⚠ ", "", 1), " ".join(LONG.split()))

    def test_a_short_line_is_left_alone(self):
        # The control: this must not start folding things that fit.
        rows = drawn(render.ok, "tools off", self.t)
        self.assertEqual(rows, ["  ✓ tools off"])

    def test_it_fits_the_terminal_it_is_given(self):
        for cols in (60, 80, 120):
            with self.subTest(cols=cols):
                for r in drawn(render.warn, LONG, self.t, cols=cols):
                    self.assertLessEqual(len(r), cols, f"{r!r} overruns")

    def test_a_newline_you_typed_is_still_a_newline(self):
        # Four rows: the card's opening rule, your two lines, and the
        # light rule that closes it.
        rows = drawn(render.user_line, "first\nsecond", self.t)
        self.assertEqual(len(rows), 4)
        self.assertTrue(rows[2].startswith("  second"))


if __name__ == "__main__":
    unittest.main()


class TheBootReadout(unittest.TestCase):
    BITS = [
        "Qwen3.5-4B Q4_K_XL",
        "ctx 32k",
        "temp 0.7",
        "74°C",
        "3631MiB",
        "tools 27",
    ]

    def line(self, cols: int) -> str:
        """One row of the readout, as print_status would draw it."""
        from yvsai.ui import status

        fake = type("Fake", (), {"t": theme.get(theme.DEFAULT)})()
        prev = status.status_bits
        status.status_bits = lambda _app: self.BITS
        self.addCleanup(setattr, status, "status_bits", prev)
        rows = drawn(lambda: status.print_status(fake), cols=cols)
        self.assertEqual(len(rows), 1, f"{cols} cols drew {len(rows)} rows")
        return rows[0]

    def test_it_never_takes_a_second_row(self):
        for cols in (60, 70, 84, 100, 140):
            with self.subTest(cols=cols):
                row = self.line(cols)
                self.assertLessEqual(len(row), cols, repr(row))
                self.assertNotIn("\n", row)

    def test_the_model_survives_the_cropping(self):
        # Drop from the end, so what is left is what matters most.
        self.assertIn("Qwen3.5-4B", self.line(60))

    def test_it_no_longer_advertises_keys(self):
        self.assertNotIn("^P", self.line(140))
        self.assertNotIn("^C", self.line(140))
