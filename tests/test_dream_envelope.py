"""A row handed to the dreamer names the message it is."""

from __future__ import annotations

import re
import unittest
from unittest import mock

from yvsai.core import provenance

_FIRST_TAG = re.compile(r"<[a-z_]+_[0-9a-f]+\b[^>]*>")


def _first_tag(text: str) -> str:
    m = _FIRST_TAG.search(text)
    assert m, text
    return m.group(0)


class ARowNamesItsMessage(unittest.TestCase):
    def test_a_users_row(self):
        out = provenance.row("user", "use uv, not pip", seq=46)
        self.assertTrue(out.startswith("<user_message_"), out)
        self.assertIn('seq="46"', _first_tag(out))

    def test_a_reply_with_its_calls(self):
        calls = [{"function": {"name": "bash", "arguments": '{"c":"ls"}'}}]
        out = provenance.row("assistant", "looking", calls=calls, seq=7)
        self.assertIn('seq="7"', _first_tag(out))
        self.assertIn("calls: bash(", out)

    def test_a_stored_container_handed_on(self):
        stored = provenance.user_message("the stored words")
        out = provenance.row("user", "[2026-11-26 14:35 CET] " + stored, seq=3)
        tag = _first_tag(out)
        self.assertIn('seq="3"', tag)
        self.assertIn(_first_tag(stored)[:-1], tag)
        self.assertIn("the stored words", out)


class NoSeqIsTheOldBytes(unittest.TestCase):
    def test_without_seq_nothing_moves(self):
        with mock.patch.object(provenance, "nonce", return_value="abcd"):
            a = provenance.row("user", "hello", at=1795000000.0)
            b = provenance.row("user", "hello", at=1795000000.0, seq=None)
        self.assertEqual(a, b)
        self.assertNotIn("seq=", a)


if __name__ == "__main__":
    unittest.main()
