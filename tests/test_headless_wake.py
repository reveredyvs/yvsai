"""A wake sentinel is a Repl's word, and a Session has no composer to say it
in.
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.core.session import Session  # noqa: E402


class AWakeIsNotATurn(unittest.TestCase):
    def _session(self):
        s = Session.__new__(Session)
        s.sent = []
        s._send = lambda text, telegram=False: s.sent.append(text)
        return s

    def test_a_sentinel_is_dropped_headless(self):
        for word in ("\x00agents", "\x00peer", "\x00jobs", "\x00plan"):
            with self.subTest(word=word):
                s = self._session()
                s._submit(word)
                self.assertEqual(s.sent, [])

    def test_a_real_line_is_still_the_turn(self):
        s = self._session()
        s._submit("summarise the diff")
        self.assertEqual(s.sent, ["summarise the diff"])
