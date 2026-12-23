from __future__ import annotations

import pty
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tests"))

from pty_screen import HAVE_PYTE, Driver  # noqa: E402


def _has(rows, text) -> bool:
    return any(text in r for r in rows)


def _rows_with(rows, text) -> list[str]:
    return [r for r in rows if text in r]


@unittest.skipUnless(
    hasattr(pty, "fork") and HAVE_PYTE, "needs a pty and pyte"
)
class TheScreen(unittest.TestCase):
    frames: dict[str, list[str]] = {}

    @classmethod
    def setUpClass(cls):
        with Driver(cols=120, rows=40) as d:
            cls.frames = d.run(
                [
                    # A fourth element is what the frame
                    # waits for; the number is then a
                    # deadline (Driver.run says why).
                    ("provider", b"/provider use stub\r", 3.0),
                    ("typed", b"/sk", 6.0, "/skills"),
                    ("escaped", b"\x1b", 1.2),
                    ("again", b"/mo", 6.0, "/model"),
                    ("cleared", b"\x15", 0.8),
                    ("band", b"do the task\r", 45.0, "Turn"),
                    ("opened", b"\x0f", 6.0, "[project]"),
                    ("panel", b"/params\r", 8.0, "temperature"),
                    ("closed", b"\x1b", 1.0),
                ]
            )

    # -- the mouse ----------------------------------------------------------

    def test_a_click_on_a_fold_opens_it_when_scrolled(self):
        import os

        with Driver(cols=120, rows=16) as d:
            d.run(
                [
                    ("provider", b"/provider use stub\r", 3.0),
                    ("band", b"do the task\r", 45.0, "Turn"),
                ]
            )
            os.write(d.fd, b"\x1b[<64;10;5M")  # wheel up one notch
            d._pump(0.8)
            before = d.snap()
            folds = [i for i, r in enumerate(before) if "┆" in r and "⋯" in r]
            self.assertTrue(folds, "\n".join(before))
            y = folds[-1] + 1  # SGR is 1-based
            os.write(d.fd, f"\x1b[<0;8;{y}M".encode())
            os.write(d.fd, f"\x1b[<0;8;{y}m".encode())
            d._pump(1.5)
            self.assertNotEqual(d.snap(), before, "the click changed nothing")

    # -- the palette --------------------------------------------------------

    def test_the_palette_lists_matches_for_what_was_typed(self):
        self.assertTrue(_has(self.frames["typed"], "/skills"))

    def test_escape_clears_the_bare_word_and_the_list(self):
        rows = self.frames["escaped"]
        self.assertFalse(_has(rows, "/skills"))
        self.assertFalse(_has(rows, "❯ /sk"))

    def test_the_palette_comes_back_on_the_next_slash(self):
        """The regression: `dismissed` was cleared only while the palette was
        drawn, so one Escape killed it for the session."""
        self.assertTrue(_has(self.frames["again"], "/model"))

    # -- the band -----------------------------------------------------------

    def test_the_turn_ends_with_one_footer_row(self):
        rows = self.frames["band"]
        footers = _rows_with(rows, "Turn")
        self.assertTrue(footers, "\n".join(rows))
        self.assertTrue(any("2 calls" in r for r in footers), footers)

    def test_the_thought_sits_on_the_rail(self):
        self.assertTrue(_has(self.frames["band"], "✵ Think"))

    def test_no_running_head_is_left_behind(self):
        self.assertFalse(_has(self.frames["band"], "◍"))

    def test_no_gap_opens_inside_the_band(self):
        rows = self.frames["band"]
        start = next(i for i, r in enumerate(rows) if "do the task" in r)
        end = next(i for i, r in enumerate(rows) if "Turn" in r and i > start)
        inside = rows[start + 1 : end]
        blanks = [i for i, r in enumerate(inside) if not r.strip()]
        for a, b in zip(blanks, blanks[1:], strict=False):
            self.assertNotEqual(b, a + 1, "two blank rows in the band")

    def test_ctrl_o_opens_the_newest_call(self):
        self.assertFalse(_has(self.frames["band"], "[project]"))
        self.assertTrue(_has(self.frames["opened"], "[project]"))

    # -- a listing ----------------------------------------------------------

    def test_params_opens_a_panel_over_the_session(self):
        rows = self.frames["panel"]
        self.assertTrue(_has(rows, "temperature"))
        self.assertTrue(_has(rows, "params"))

    def test_escape_closes_it_and_the_band_is_still_there(self):
        rows = self.frames["closed"]
        self.assertFalse(_has(rows, "temperature"))
        self.assertTrue(_has(rows, "Turn"))


class TheDriverCanRunAnotherProgram(unittest.TestCase):
    """`make dist-test` hands the driver a BUILT binary, so the feed stub,
    keystrokes and pyte grid that test the source test the ELF."""

    def test_the_default_is_the_source_tree(self):
        d = Driver.__new__(Driver)
        Driver.__init__(d)
        self.assertEqual(d.argv, [sys.executable, "-m", "yvsai"])
        self.assertTrue(d.set_pythonpath)

    def test_a_binary_gets_no_pythonpath(self):
        d = Driver.__new__(Driver)
        Driver.__init__(d, argv=["/opt/yvsai/yvsai.dist/yvsai"])
        self.assertEqual(d.argv, ["/opt/yvsai/yvsai.dist/yvsai"])
        self.assertFalse(d.set_pythonpath)


@unittest.skipUnless(
    hasattr(pty, "fork") and HAVE_PYTE, "needs a pty and pyte"
)
class InitIsQuietOnTheGrid(unittest.TestCase):
    """`/init` draws the line you typed and not the brief it composed."""

    frames: dict[str, list[str]] = {}

    @classmethod
    def setUpClass(cls):
        import os
        import tempfile

        cls.work = tempfile.mkdtemp(prefix="yvsai-init-")
        was = os.getcwd()
        os.chdir(cls.work)
        try:
            with Driver(cols=120, rows=40) as d:
                cls.frames = d.run(
                    [
                        ("provider", b"/provider use stub\r", 3.0),
                        ("init", b"/init write\r", 45.0, "Turn"),
                    ]
                )
        finally:
            os.chdir(was)

    def test_the_typed_line_is_on_screen(self):
        self.assertTrue(_has(self.frames["init"], "/init"))

    def test_the_command_says_which_file_it_is_writing(self):
        rows = self.frames["init"]
        self.assertTrue(_has(rows, "writing"))
        self.assertTrue(_has(rows, "AGENTS.md"))

    def test_the_brief_is_not_drawn_as_a_user_line(self):
        rows = self.frames["init"]
        self.assertFalse(_has(rows, "arriving cold"))
        self.assertFalse(_has(rows, "Read the repo first"))


if __name__ == "__main__":
    unittest.main()
