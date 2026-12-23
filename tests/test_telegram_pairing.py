"""Pairing: a QR on this terminal, a /start on your phone, an owner locked."""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))


def _restore_home(prev) -> None:
    if prev is None:
        os.environ.pop("YVSAI_HOME", None)
    else:
        os.environ["YVSAI_HOME"] = prev


class DeepLinkAndQR(unittest.TestCase):
    def _tg(self):
        from yvsai.core import telegram as tg

        return tg

    def test_deep_link_is_a_start_url(self):
        tg = self._tg()
        self.assertEqual(
            tg.deep_link("yvsbot", "abc123"),
            "https://t.me/yvsbot?start=abc123",
        )

    def test_deep_link_strips_a_leading_at(self):
        tg = self._tg()
        self.assertEqual(
            tg.deep_link("@yvsbot", "s"), "https://t.me/yvsbot?start=s"
        )

    def test_a_secret_is_unguessable_and_unique(self):
        tg = self._tg()
        a, b = tg.new_secret(), tg.new_secret()
        self.assertNotEqual(a, b)
        self.assertGreaterEqual(len(a), 16)

    def test_a_secret_is_start_param_safe(self):
        # No '-' or '_' (which token_urlsafe can lead with)
        tg = self._tg()
        for _ in range(50):
            s = tg.new_secret()
            self.assertTrue(
                s.isalnum(), f"secret must be alphanumeric, got {s!r}"
            )

    def test_qr_is_a_non_empty_square_block(self):
        tg = self._tg()
        lines = tg.qr_lines("https://t.me/yvsbot?start=abc123")
        self.assertTrue(lines)
        widths = {len(ln) for ln in lines}
        self.assertEqual(len(widths), 1, "QR rows must be equal width")
        self.assertGreater(widths.pop(), 0)

    def test_different_data_renders_differently(self):
        tg = self._tg()
        self.assertNotEqual(tg.qr_lines("one"), tg.qr_lines("two"))


class Pairing(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        prev = os.environ.get("YVSAI_HOME")
        os.environ["YVSAI_HOME"] = self.tmp.name
        self.addCleanup(lambda: _restore_home(prev))

    def _tg(self):
        from yvsai.core import telegram as tg

        return tg

    def _owner(self) -> int:
        from yvsai.store import telegram as store

        return store.load()["owner_chat_id"]

    def test_the_right_secret_locks_the_owner(self):
        tg = self._tg()
        secret = tg.open_pairing()
        self.assertEqual(self._owner(), 0)  # unpaired until redeemed
        self.assertEqual(tg.redeem(secret, 99), "paired")
        self.assertEqual(self._owner(), 99)

    def test_a_wrong_secret_pairs_nobody(self):
        tg = self._tg()
        tg.open_pairing()
        self.assertEqual(tg.redeem("not-the-secret", 99), "mismatch")
        self.assertEqual(self._owner(), 0)

    def test_no_pending_pairing(self):
        tg = self._tg()
        self.assertEqual(tg.redeem("anything", 99), "no_pending")
        self.assertEqual(self._owner(), 0)

    def test_the_secret_is_one_time(self):
        tg = self._tg()
        secret = tg.open_pairing()
        self.assertEqual(tg.redeem(secret, 99), "paired")
        # A replay of the same /start must not re-pair or re-open the
        # window.
        self.assertEqual(tg.redeem(secret, 5), "no_pending")
        self.assertEqual(self._owner(), 99)

    def test_an_expired_secret_pairs_nobody(self):
        tg = self._tg()
        secret = tg.open_pairing(ttl=600)
        # Redeem well past the window (clock injected, no sleeping).
        self.assertEqual(tg.redeem(secret, 99, now=10**12), "expired")

    def test_pairing_open_tracks_the_window(self):
        tg = self._tg()
        self.assertFalse(tg.pairing_open())  # nothing pending
        tg.open_pairing(ttl=600)
        self.assertTrue(tg.pairing_open())  # a fresh window
        self.assertFalse(tg.pairing_open(now=10**12))  # long expired
        self.assertEqual(self._owner(), 0)


if __name__ == "__main__":
    unittest.main()
