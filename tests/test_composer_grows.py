"""The composer grows to fit what you are typing."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.ui import theme  # noqa: E402
from yvsai.ui.screen import Screen, Transcript  # noqa: E402


class ComposerHeight(unittest.TestCase):
    def setUp(self):

        from prompt_toolkit.application import create_app_session
        from prompt_toolkit.input import create_pipe_input
        from prompt_toolkit.output import DummyOutput

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        pipe = self.enterContext(create_pipe_input())
        self.enterContext(create_app_session(input=pipe, output=DummyOutput()))
        self.screen = Screen(
            theme.get(theme.DEFAULT), str(Path(tmp.name) / "h"), Transcript()
        )
        self.screen.width = lambda: 80
        self.screen.height = lambda: 40

    def measure(self, text: str):
        """The Dimension the composer reports for this text."""
        import asyncio

        async def go():
            self.screen.input.buffer.text = text
            return self.screen.input.window.preferred_height(80 - 5, 40)

        return asyncio.run(go())

    def rows(self, text: str) -> int:
        return self.measure(text).preferred

    def test_one_line_is_one_row(self):
        # The control: an empty composer must not take six rows.
        self.assertEqual(self.rows(""), 1)
        self.assertEqual(self.rows("short"), 1)

    def test_a_wrapped_line_takes_two_rows(self):
        self.assertGreaterEqual(
            self.rows("x" * 150),
            2,
            "a line twice the width of the box still claims one row",
        )

    def test_typed_newlines_take_a_row_each(self):
        self.assertEqual(self.rows("one\ntwo\nthree"), 3)

    def test_it_stops_at_six(self):
        """Bounded, or a pasted file eats the transcript."""
        self.assertLessEqual(self.rows("y\n" * 200), 6)
        self.assertEqual(self.rows("y\n" * 200), 6)

    def test_the_ceiling_is_reachable_at_all(self):
        d = self.measure("z\n" * 20)
        self.assertEqual(d.max, 6, f"the box can never exceed {d.max} row(s)")


if __name__ == "__main__":
    unittest.main()
