"""Rebuilt clean."""

from __future__ import annotations

import json
import os
import stat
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


class TelegramStore(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        prev = os.environ.get("YVSAI_HOME")
        os.environ["YVSAI_HOME"] = self.tmp.name
        self.addCleanup(lambda: _restore_home(prev))
        # The env token wins over everything, so a stray one in the
        # real environment would mask the file the token() test is
        # checking.
        prev_tok = os.environ.pop("YVSAI_TELEGRAM_API_KEY", None)
        self.addCleanup(
            lambda: (
                prev_tok is not None
                and os.environ.__setitem__("YVSAI_TELEGRAM_API_KEY", prev_tok)
            )
        )

    def _store(self):
        from yvsai.store import telegram as tg

        return tg

    def _write(self, data: dict) -> None:
        from yvsai import paths

        paths.telegram_file().parent.mkdir(parents=True, exist_ok=True)
        paths.telegram_file().write_text(json.dumps(data))

    def test_defaults_when_absent(self):
        cfg = self._store().load()
        self.assertEqual(cfg["owner_chat_id"], 0)
        self.assertEqual(cfg["token"], "")
        self.assertEqual(cfg["poll_seconds"], 25)

    def test_a_string_chat_id_is_coerced(self):
        """The max_tokens lesson."""
        self._write({"owner_chat_id": "123"})
        self.assertEqual(self._store().load()["owner_chat_id"], 123)

    def test_a_bad_chat_id_falls_back_and_is_announced(self):
        tg = self._store()
        self._write({"owner_chat_id": "not-a-number"})
        cfg = tg.load()
        self.assertEqual(cfg["owner_chat_id"], 0)
        self.assertTrue(any("owner_chat_id" in n for n in tg.notes()))

    def test_poll_seconds_is_clamped(self):
        self._write({"poll_seconds": 9999})
        self.assertLessEqual(self._store().load()["poll_seconds"], 50)

    def test_save_writes_only_non_defaults(self):
        from yvsai import paths

        self._store().save(
            {
                "token": "",
                "owner_chat_id": 0,
                "enabled": False,
                "poll_seconds": 25,
                "paired_at": "",
            }
        )
        on_disk = json.loads(paths.telegram_file().read_text())
        on_disk.pop("_readme", None)
        self.assertEqual(on_disk, {})

    def test_save_then_load_round_trips_a_pairing(self):
        tg = self._store()
        tg.save({"owner_chat_id": 42, "paired_at": "2026-08-25T06:00:00"})
        cfg = tg.load()
        self.assertEqual(cfg["owner_chat_id"], 42)
        self.assertEqual(cfg["paired_at"], "2026-08-25T06:00:00")

    def test_the_file_is_owner_only(self):
        from yvsai import paths

        self._store().save({"owner_chat_id": 7})
        mode = stat.S_IMODE(paths.telegram_file().stat().st_mode)
        self.assertEqual(mode, 0o600)

    def test_a_paired_peer_is_carried_to_owner(self):
        """Keep-the-bot-env: a chat already paired under the old peers list
        must not be silently revoked by the rebuild."""
        tg = self._store()
        self._write(
            {"token": "x", "peers": [{"chat_id": 555, "scope": "owner"}]}
        )
        cfg = tg.load()
        self.assertEqual(cfg["owner_chat_id"], 555)
        self.assertTrue(
            any("peers" in n or "carried" in n for n in tg.notes())
        )

    def test_token_prefers_env(self):
        tg = self._store()
        self._write({"token": "from-file"})
        os.environ["YVSAI_TELEGRAM_API_KEY"] = "from-env"
        self.addCleanup(lambda: os.environ.pop("YVSAI_TELEGRAM_API_KEY", None))
        tok, _src = tg.token()
        self.assertEqual(tok, "from-env")

    def test_token_falls_back_to_file(self):
        tg = self._store()
        self._write({"token": "from-file"})
        tok, src = tg.token()
        self.assertEqual(tok, "from-file")

    def test_ensure_file_creates_it_without_clobbering(self):
        from yvsai import paths

        tg = self._store()
        self.assertFalse(paths.telegram_file().exists())
        tg.ensure_file()
        self.assertTrue(paths.telegram_file().exists())
        # A second call must not wipe what a user pasted in.
        self._write({"token": "mine"})
        tg.ensure_file()
        self.assertEqual(tg.load()["token"], "mine")


if __name__ == "__main__":
    unittest.main()
