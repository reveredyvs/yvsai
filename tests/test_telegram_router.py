"""Owner-only inbound: what a raw Telegram update is allowed to do."""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))


class Classify(unittest.TestCase):
    def _tg(self):
        from yvsai.core import telegram as tg

        return tg

    def test_a_text_message(self):
        tg = self._tg()
        up = {
            "update_id": 10,
            "message": {
                "message_id": 3,
                "chat": {"id": 42},
                "text": "hello",
            },
        }
        msg = tg.classify(up)
        self.assertEqual(msg["kind"], "message")
        self.assertEqual(msg["chat_id"], 42)
        self.assertEqual(msg["text"], "hello")
        self.assertEqual(msg["update_id"], 10)

    def test_a_button_tap(self):
        tg = self._tg()
        up = {
            "update_id": 11,
            "callback_query": {
                "id": "cbid",
                "data": "approve:7",
                "message": {"message_id": 9, "chat": {"id": 42}},
            },
        }
        msg = tg.classify(up)
        self.assertEqual(msg["kind"], "callback")
        self.assertEqual(msg["chat_id"], 42)
        self.assertEqual(msg["data"], "approve:7")
        self.assertEqual(msg["callback_id"], "cbid")

    def test_an_unsupported_update_is_dropped(self):
        tg = self._tg()
        self.assertIsNone(tg.classify({"update_id": 1, "poll": {}}))

    def test_a_photo_is_media_at_its_largest_size(self):
        tg = self._tg()
        up = {
            "update_id": 5,
            "message": {
                "message_id": 2,
                "chat": {"id": 42},
                "caption": "look",
                "photo": [{"file_id": "small"}, {"file_id": "big"}],
            },
        }
        msg = tg.classify(up)
        self.assertEqual(msg["kind"], "media")
        self.assertEqual(msg["media_type"], "photo")
        self.assertEqual(msg["file_id"], "big")
        self.assertEqual(msg["caption"], "look")

    def test_a_voice_note_is_media(self):
        tg = self._tg()
        up = {
            "update_id": 6,
            "message": {
                "message_id": 3,
                "chat": {"id": 42},
                "voice": {"file_id": "v1", "duration": 3},
            },
        }
        msg = tg.classify(up)
        self.assertEqual(msg["media_type"], "voice")
        self.assertEqual(msg["file_id"], "v1")

    def test_start_payload(self):
        tg = self._tg()
        self.assertEqual(tg.start_payload("/start ABC123"), "ABC123")
        self.assertEqual(tg.start_payload("/start"), "")
        self.assertIsNone(tg.start_payload("hello"))
        self.assertIsNone(tg.start_payload("/status"))


class Route(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        prev = os.environ.get("YVSAI_HOME")
        os.environ["YVSAI_HOME"] = self.tmp.name
        self.addCleanup(
            lambda: (
                os.environ.__setitem__("YVSAI_HOME", prev)
                if prev is not None
                else os.environ.pop("YVSAI_HOME", None)
            )
        )

    def _tg(self):
        from yvsai.core import telegram as tg

        return tg

    def _msg(self, chat_id, text, kind="message"):
        return {
            "kind": kind,
            "chat_id": chat_id,
            "text": text,
            "update_id": 1,
        }

    def test_a_start_payload_is_a_pairing_attempt(self):
        tg = self._tg()
        cfg = {"owner_chat_id": 0}
        self.assertEqual(
            tg.route(cfg, self._msg(500, "/start SEKRET")),
            ("pair", "SEKRET"),
        )

    def test_the_owner_is_accepted(self):
        tg = self._tg()
        cfg = {"owner_chat_id": 42}
        kind, payload = tg.route(cfg, self._msg(42, "do a thing"))
        self.assertEqual(kind, "owner")

    def test_a_stranger_is_ignored(self):
        tg = self._tg()
        cfg = {"owner_chat_id": 42}
        self.assertEqual(
            tg.route(cfg, self._msg(999, "let me in"))[0], "ignore"
        )

    def test_a_stranger_button_tap_is_ignored(self):
        tg = self._tg()
        cfg = {"owner_chat_id": 42}
        msg = self._msg(999, "", kind="callback")
        self.assertEqual(tg.route(cfg, msg)[0], "ignore")

    def test_an_unpaired_bot_ignores_ordinary_messages(self):
        """No owner yet, and it is not a /start."""
        tg = self._tg()
        cfg = {"owner_chat_id": 0}
        self.assertEqual(tg.route(cfg, self._msg(500, "hello?"))[0], "ignore")


if __name__ == "__main__":
    unittest.main()
