"""The composer's own prompt may not change width."""

from __future__ import annotations

import sys
import tempfile
import unicodedata
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.ui.theme import SKINS  # noqa: E402


class ThePromptIsOneWidth(unittest.TestCase):
    def setUp(self):
        from prompt_toolkit.application import create_app_session
        from prompt_toolkit.input import create_pipe_input
        from prompt_toolkit.output import DummyOutput

        from yvsai.ui import theme
        from yvsai.ui.screen import Screen, Transcript

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        pipe = self.enterContext(create_pipe_input())
        self.enterContext(create_app_session(input=pipe, output=DummyOutput()))
        self.screen = Screen(
            theme.get(theme.DEFAULT), str(Path(tmp.name) / "h"), Transcript()
        )

    def prompt(self, busy: bool) -> str:
        self.screen.busy = busy
        return "".join(t for _c, t in self.screen._prompt_fragments())

    def test_it_is_the_same_length_running_or_not(self):
        self.assertEqual(len(self.prompt(False)), len(self.prompt(True)))

    def test_neither_state_carries_an_ambiguous_glyph(self):
        # The bug itself.
        for busy in (False, True):
            for ch in self.prompt(busy):
                with self.subTest(busy=busy, ch=ch):
                    self.assertNotEqual(
                        unicodedata.east_asian_width(ch),
                        "A",
                        f"{ch!r} U+{ord(ch):04X} "
                        f"{unicodedata.name(ch, '?')} shifts the composer",
                    )

    def test_the_two_states_are_still_told_apart(self):
        # The control. Fixing the width by making them identical would
        # take away the only sign on screen that a turn is running.
        self.assertNotEqual(self.prompt(False), self.prompt(True))


class EverySkinsPromptToo(unittest.TestCase):
    """A skin sets its own prompt, so the guarantee has to hold for all of them
    rather than for whichever one the test happened to load."""

    def test_no_skin_prompt_is_ambiguous(self):
        for name, skin in SKINS.items():
            for ch in skin.prompt:
                with self.subTest(skin=name, ch=ch):
                    self.assertNotEqual(unicodedata.east_asian_width(ch), "A")


if __name__ == "__main__":
    unittest.main()
