from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.backend.providers import Provider, chat_settings  # noqa: E402
from yvsai.core.client import ChatClient, Message  # noqa: E402


def provider(kind: str = "") -> Provider:
    return Provider(
        name="sub" if kind else "api",
        base_url="http://127.0.0.1:8327/v1",
        model="claude-sonnet-5-5",
        kind=kind,
    )


def body(remote: Provider, think: str = "high") -> dict:
    settings = chat_settings({"think": think}, remote)
    return ChatClient(remote.base_url).chat_body(
        [Message("user", "hi")], settings
    )


class TheSubscriptionAsksForItsThinking(unittest.TestCase):
    def test_a_level_asks_for_the_summary(self):
        for level in ("low", "medium", "high"):
            with self.subTest(level=level):
                b = body(provider("subscription"), level)
                self.assertTrue(b.get("include_reasoning"), b)
                self.assertNotEqual(b.get("reasoning_effort"), "none")

    def test_off_asks_for_nothing(self):
        b = body(provider("subscription"), "off")
        self.assertEqual(b.get("reasoning_effort"), "none")
        self.assertNotIn("include_reasoning", b)

    def test_an_api_endpoint_is_never_sent_it(self):
        b = body(provider("api"), "high")
        self.assertNotIn("include_reasoning", b)
        self.assertNotIn("include_reasoning", body(provider(""), "high"))

    def test_a_local_server_is_never_sent_it(self):
        b = ChatClient("http://127.0.0.1:8080/v1").chat_body(
            [Message("user", "hi")], {"think": "high"}
        )
        self.assertNotIn("include_reasoning", b)


if __name__ == "__main__":
    unittest.main()
