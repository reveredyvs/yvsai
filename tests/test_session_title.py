"""A conversation is titled after the user, never after the harness."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.core.client import Message  # noqa: E402
from yvsai.store.settings import _title_from  # noqa: E402


class TitleSkipsTheHarness(unittest.TestCase):
    def test_a_command_note_is_not_a_title(self):
        msgs = [
            Message(
                role="user",
                content="[System: the user ran /provider add newp here]\n"
                "⚠ newp added, but the key prompt failed — not set",
            ),
            Message(role="assistant", content="noted"),
            Message(role="user", content="explain the registry to me"),
        ]
        self.assertEqual(_title_from(msgs), "explain the registry to me")

    def test_nothing_but_notes_gives_no_title(self):
        msgs = [
            Message(role="user", content="[System: the user ran /mcp here]"),
            Message(role="assistant", content="ok"),
        ]
        self.assertEqual(_title_from(msgs), "")

    def test_a_plain_first_message_still_wins(self):
        msgs = [
            Message(role="user", content="hello   there"),
            Message(role="assistant", content="hi"),
            Message(role="user", content="second"),
        ]
        self.assertEqual(_title_from(msgs), "hello there")


if __name__ == "__main__":
    unittest.main()
